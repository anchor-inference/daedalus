import { useContextActions } from "../ui/context-menu";
import { Component, Fragment, Suspense, createContext, lazy, memo, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import type { ReactElement, ReactNode } from "react";
import { createPortal } from "react-dom";
import { api, ApiError, AsrStatus, ModelFallback, ProviderUsage, type TurnAccount, Schedule, SessionCheckpoints, SlashCommand, SkillEntry, MessageView, RunOutcome, type RunSpeed, SessionDetail, Compacting, type SessionFolder, type SessionGoal, type Question, type SessionTranslation, type MessageTranslation, type TranslatingMessage } from "../api";
import { Chevron, Dot, Status, copyText, fmtInt, fmtUsd, statusWord, timeAgo } from "../ui/components";
import { MenuItem, OverflowMenu, Sheet, confirmDialog, toast as actionToast } from "../ui/dialogs";
import { absDate, absTime, clock, commandPreview, duration, fullTime, planName, plainPreview, shortDateTime, stamp, waitingWords } from "../format";
import { useMinute } from "../minute";
import { HostMark } from "../runon";
import { Research, ResearchPanel, researchPhase, useResearch } from "../research";
import { takeResearch } from "../researchstart";
import { PrivateBadge, isPrivate } from "../privatechat";
import { isProject } from "../grouping";
import { readPrefs, type Prefs } from "../appearance";
import { EVIDENCE_EVENT, EvidenceRequest, codeBlock, renderCached, renderMarkdown } from "../md";
import { confirmAsync, errorText, fmtBytes, fmtTok, haptic } from "../ui";
import { Icon, IconName } from "../icons";
import { AuthImg, FilePreview, PreviewSource, canPreview, downloadHref, fileGlyph, previewKind, sessionBase } from "../preview";
import { followSession } from "../sessionstream";
import { useEvent } from "../events";
import { Activity, LiveStore, RunFailure, Segment, SummaryItem, SystemNote, ToolItem, Turn, activitySummary, answerTime, applyLive, buildTurns, closingText, createLiveStore, currentStep, cutOff, execJob, familyCounts, isOlderPage, liveAfter, liveBase, instant, prepend, producedFiles, reconcile, researchRows, splitActivity } from "../turns";
import { mergeSpeeds, speedWords } from "../turnspeed";
import { uiStep } from "../computerstep";
import { Explorer } from "../explorerpanel";
import { watchChanges } from "../fileops";
import { DiffView } from "../previewparts";
import { looksLikeDiff } from "../diff";
import { KeptFiles, LineFigures, TurnFiles } from "../artifact";
import { MessageAttachments } from "../attachcards";
import { lineChange, placeOf, sumLines, turnFiles, turnPages } from "../turnfiles";
import { PageCards } from "../pagecard";
import { ArtifactCards } from "../artifacts/ArtifactCard";
import { listKey as artifactListKey, turnArtifacts, type Artifact } from "../artifacts/model";
import { ScheduleCard, scheduleCardIds } from "../schedulecard";
import { openSchedules } from "../schedules/host";
import { useScheduleActions } from "../schedules/actions";
import { WidgetFrames } from "../widgetframe";
import { drawnWidgets } from "../widget";
import { useReveal } from "../reveal";
import { withoutAttachedList } from "../keptfiles";
import { FileGallery, InlineMedia, mediaCopyText, splitMediaAnswer, withoutMediaRefs } from "../media";
import { SavedToMemory } from "../memory/savedchip";
import { conversationMedia, galleryFor, toolImageSource, toolSource, viewerTarget, type HostSource } from "../mediaroute";
import { Answer, Composer, ComposerHandle, type ComposerSave } from "../composerbox";
import type { AgentLangChoice } from "../agentlang";
import { Approval, QueuedMessage, ReturnedMessage, pendingApproval, requestCallId, waitingApproval, queuedAfter, questionsKey, readQueued, readReturned, returnedDraft, returnedNoticeKey, settledIds, withQueued } from "../composer";
import { ModelChoice } from "../modelselect";
import { effortWord } from "../effortselect";
import { MoveSessionSheet } from "../projects";
import { MakeProjectSheet, makeProjectCommand } from "../chatproject";
import { panelShortcut } from "../panel";
import { Panel, usePanel, usePanelWidth } from "../panelhost";
import { PaneKeys, SplitPaneRole, openAlone, placePanel, startPaneDrag } from "../splitstore";
import { SessionDetails } from "../details";
import { HandoffLine, ImportBanner } from "../imports/ImportedChat";
import { harnessMeta } from "../imports/model";
import { JobsTab } from "../jobs";
import { markAnchor, navigate, pathFor, projectHome, projectSessionPath, sessionPath, useAnchor, useRoute } from "../router";
import { turnFor, withOlder } from "../anchor";
import { ChatSearch } from "../chatsearch";
import { ComputerBanner, ComputerButton, ComputerSheet, useComputer } from "../computer";
import { takeComputerSheet } from "../chatkind";
import { FromTerminal, MirrorAway, MirrorHead, MirrorNoticeLine, MirrorTasks, mirrorOf, useAnsweredInTerminal } from "../mirror";
import { RemoteHead, RemotePaused, remoteOf, remotePlace, useRemoteState } from "../remote";
import { useMedia } from "../ui/index";
import { SCROLL_KEYS, Windowed, keepOpened, openedLine, stillAtEnd, type OpenedLine, type WindowedHandle } from "../virtual";
import { DICT, lang, plural, t } from "../i18n";
import { groupDetail, groupName, searchedGroup } from "../toolgroups";
import { usePresenceScope } from "../presence";
import { endsTerminals, TerminalButton, TerminalDock, TerminalFull, TerminalSheet, useSessionTerminals, useTerminalDock } from "../terminal/dock";
import { dockShortcut, insideTerminal, isMac, terminalCommandKey } from "../terminal/keys";
import { tabsFor, type PanelTab } from "../panel";
import { EventCard, FocusChat, FocusChatContext, MessageFate, ReplyChip, ReplyQuote, StepsCard, currentReply, setReply, stepDescription, useAnsweredMark, useFocusChat } from "../project/chat";
import { GoalStrip } from "../project/goalstrip";
import { ChatGoalStrip, GoalEventLine, goalMarkLabel, goalMarkTitle } from "../chatgoal";
import { excerptOf, messageBody, uploadText } from "../project/goalmodel";
import { QuestionsLine, QuestionsPanel } from "../questions/QuestionsPanel";
import { AskRecord } from "../questions/AskRecord";
import { useQuestions, type QuestionScope } from "../questions/data";
import { StaffControls, StaffFacts, StaffHeader, StaffMessages, StaffWho, useMember } from "../project/staff";
import { BriefPage, FoldersPage, WakeupsPage } from "../project/pages";
import { worktreesKey, type Listing as WorktreeListing } from "../project/ProjectWorktrees";
import { worktreeFolders } from "../project/worktreefolders";
import { ChatBoard, boardNow, boardTally } from "../board/ChatBoard";
import { ProjectBoard } from "../board/ProjectBoard";
import { useMain } from "../main/data";
import { ShareSheet } from "../share";
import { LiveLinkChip } from "../livelink";
import { inShare, setVisitPick, visitLimits, type VisitPick } from "../visit";
import { AgentsTab, TalkApprovals, agentsWaiting, useAgentTalks, useAgentsAutoOpen } from "../agenttalk";
import { GuestCard, GuestLinksSheet } from "../guestlinks";
import { deviceSaving, useBrowsers } from "../browser/data";
import { ApprovalChip, chromeApprovalsShown } from "../browser/approvals";
import { ApprovalsList } from "../approvallist";
import { BypassMark } from "../bypass";
import { CliBadge, NativeMark } from "../nativemode";
import { type NativeVendor, nativeVendorOf, unattendedNotice, vendorName } from "../native";
import { BrowserTab } from "../browser/BrowserPanel";
import { BrowserPip } from "../browser/pip";
import { BrowserHeadButton, BrowserNeedsRow, useFirstOpenToast } from "../browser/phone";
import { BrowserLoginCard, loginAsk } from "../browser/login";
import { needWords, pipGroup } from "../browser/model";
import { orchestrationPathOf } from "../mode";
import { FullResult, ToolResultView } from "../toolresult";
import { SettingsChangeCard, settingsChangeIds } from "../settingschange";
import { invalidate, useQuery } from "../store";
import { sentMessageReachedTranscript } from "../pending-message";
import { Banner } from "../ui/primitives";
import { IconButton } from "../ui/primitives";
import { SecretChip } from "../secrets";
import { RawHtml } from "../rawhtml";
import { SourcesButton, SourcesPanel, hydrateRich, useTurnSources } from "../sources";
import { sourceCount, turnSources } from "../rich";
import { RenameSheet, SearchSheet, SessionMenuSheet, SessionTopBar, StateSub, type SessionRow, type SessionTile } from "./SessionPhone";
import { SubagentsTab, subagentIdFor } from "../subagents";
import { type BtwOpen, type CoachOpen, type SideChatKind, SideChats } from "../sidechat/SideChats";
import type { SideChatMode } from "../sidechat/layout";
import { parseReplies, type SentReply } from "../quotereply";
import { SelectionReply, SentReplies, revealPassage } from "../replyselect";
import { Translatable, useAskedTranslation } from "../msgtranslate";
import { COMPOSE_EVENT, ComposeTarget, type ComposeRequest } from "../annotate/compose";
import { noticeFromEvent, raiseFromError, raiseSettingNotice, SettingNoticeLines, settingRef } from "../settinglink";
import { MoveLive, useFolderMove } from "../project/moves";
import { MoveFolderSheet, movable } from "../project/MoveFolder";
import { AttachmentsPane, ChangesPane, ContextPane, MemoryPane, UsagePane, changesSummary, spendToday, useChatBoard, useChatChanges } from "../panelpanes";
import { ArtifactPane } from "../artifacts/ArtifactPane";
import { ContextChip } from "../artifacts/ContextChip";
import { takeContext } from "../artifacts/viewcontext";
import { Overview, type OverviewRow, type OverviewStatus, type OverviewUsage } from "../paneloverview";
import type { DifferenceTarget } from "../overviewfacts";
import { providerLabel } from "../details";
import type { ProjectEnvironments, QuickAgentRow, QuickWait } from "../api";
import { notesKey, type NotesListing } from "../notes/model";
import { atlasGroup, atlasStep, isAtlasTool } from "../atlas/tools";

// The Notes tab's editor and renderer are a chunk of their own, fetched the first time the tab opens.
const NotesPanel = lazy(() => import("../notes/NotesPanel").then((module) => ({ default: module.NotesPanel })));

/**
 * Markdown parsed once per text. `cacheKey` names a message that will never change again, so its
 * rendering survives the component: a turn scrolled out of the window and back in is not re-parsed.
 */
const Md = memo(function Md({ text, className, cacheKey, quote }: { text: string; className?: string; cacheKey?: string; quote?: number | null }) {
  const html = useMemo(() => (cacheKey ? renderCached(cacheKey, text) : renderMarkdown(text)), [text, cacheKey]);
  return <RawHtml className={className} html={html} onWritten={hydrateRich} quote={quote === undefined ? undefined : String(quote ?? "")} />;
});

/**
 * The operator's words in their bubble. The replies a message opens with (quotereply.ts) are drawn as
 * quotes that lead back to their passages, never as the comment markers and `>` lines the model reads.
 */
function UserWords({ text, cacheKey }: { text: string; cacheKey?: string }) {
  const { reveal } = useContext(SessionContext);
  const { replies, rest } = useMemo(() => parseReplies(text), [text]);
  return (
    <>
      {replies.length > 0 && <SentReplies replies={replies} onReveal={reveal} />}
      {rest.trim() && <Md className="msg-text" text={rest} cacheKey={cacheKey} />}
    </>
  );
}

/** How much of the end of the conversation a run's event is answered with. */
const TAIL_AFTER_EVENT = 24;
/** Events come in bursts; one read answers the burst. */
const EVENT_COALESCE_MS = 150;
/** How many older messages a page holds when the reader scrolls past the top. */
const OLDER_PAGE = 200;
/** How many older pages a link to one message may read to reach it: four thousand messages back.
 *  Further than that the chat stops and says so, rather than reading a whole history for one link. */
const ANCHOR_PAGES = 20;
/** How often a pane of the split view that is not focused repaints a streaming answer. */
const WATCHED_PACE_MS = 125;
/** Where the message a link opens is put: a little below the top of the screen, not under its edge. */
const ANCHOR_MARGIN_PX = 12;
/** How long that message stays lit, so the eye finds it among the turns around it. */
const ANCHOR_LIT_MS = 2600;
/**
 * Less than this left below the fold and the newest-message button is not offered. It was 160 px,
 * which is three or four lines of an answer: the end of a reply sat under the composer, cut mid-
 * sentence, with nothing on screen to say there was more.
 */
const AT_END_PX = 32;

// ── screen ────────────────────────────────────────────────────────────────────────────────

export type SessionScreenProps = {
  id: string;
  onBack: () => void;
  onOpen?: (id: string) => void;
  toast: (t: string) => void;
  /** Drawn by the split view (splitview.tsx), alone or as one of up to six panes: whether it is the
   *  focused pane, where the side panel goes (the grid's own column), and the pane's close and maximise. */
  split?: SplitPaneRole;
  /** Drawn beside a page that owns the address and the keys (a custom page's agent): its panel is its
   *  own and never written into the address, its header closes it, and the shortcuts are the page's. */
  aside?: boolean;
  /** Open another session beside this one; absent when the screen cannot split. */
  onSplit?: () => void;
  /** Inside a project's focus mode: the project, and whether this is its orchestrator's chat or a
   *  session of the project (a staff member's, or anyone else's working there). */
  focus?: { projectId: string; kind: "orchestrator" | "member" };
  /** Under the header, above the conversation: a project's waiting request on a phone. */
  banner?: ReactNode;
  /** In the conversation's flow, after its latest turn: the main chat's open questions and the work
   *  under way, which scroll with the chat rather than standing over it. */
  flow?: ReactNode;
  /** The composer's words while nothing runs, when the chat is not an ordinary agent's. */
  placeholder?: string;
  /** The main chat: its panel leads with every orchestrated project's questions. */
  main?: boolean;
  /** Opened by its plain address in Agents mode: a session that belongs to orchestration mode (the
   *  main chat, anything of a project with an orchestrator) moves there as soon as it is known to. */
  leaveForOrchestration?: boolean;
  /** Drawn inside another page (the companion's): the side panel starts closed whatever was last
   *  open elsewhere, and never writes the address, which belongs to the page around it. */
  embedded?: boolean;
  /** Drawn inside a small window that has a title bar of its own (the prompt coach's): no header, no
   *  terminals, no panel, and none of the chat's own tools in the composer — only the conversation. */
  bare?: boolean;
  /** Opened by a live link's visitor (``visitapp.tsx``): the conversation and its panel as the operator has
   *  them, without what reaches past the session — sharing it, deleting or moving it, a side chat, the
   *  switches that lift the operator's checks — and without writing an address the link does not have. */
  visit?: boolean;
  /** What a page drawing the chat adds to its header's actions (the Archivist's "new conversation"), so the
   *  page has one header, the chat's, rather than a bar of its own stacked over it. */
  headActions?: ReactNode;
  /** What an empty conversation shows in place of the generic "write the first message" (the Archivist's
   *  own first screen), so it never shows two. */
  emptyState?: ReactNode;
  /** Drawn inside a page that has its own header (Atlas's Today): no chat header, the page's names the place,
   *  while the composer and its tools stay whole. */
  headless?: boolean;
  /** Where a headless chat puts its helpers' button: the hosting page's own header. Atlas drew every helper as a
   *  full card under the conversation, three of them filled the screen above the composer; the button opens the
   *  same Subagents tab of the right panel every other chat has. */
  headSlot?: HTMLElement | null;
  /** A second action of the composer beside the send (Atlas's Save, which keeps the draft as a drop rather
   *  than asking); absent everywhere else. */
  composerSave?: ComposerSave;
  /** Words put into the composer, replacing its draft, each time `n` changes: the passage a side question
   *  was opened on, which the question is typed after. */
  draft?: { text: string; n: number };
};

export function SessionScreen({ id, onBack, onOpen, toast, split, aside = false, onSplit, focus, banner, flow, placeholder, main = false, leaveForOrchestration = false, embedded = false, bare = false, visit = false, headActions, emptyState, headless = false, headSlot = null, composerSave, draft }: SessionScreenProps) {
  // Each pane says which session it shows, so a split view reports both and the voice screen's
  // embedded session reports itself, without anybody reading the address.
  usePresenceScope({ session: id || undefined });
  const [detail, setDetail] = useState<SessionDetail | null>(null);
  // A chat on a vendor's own client: its history lives in that client, so the actions that rewrite
  // history here are greyed out with the reason, and a goal or a schedule first shows the notice.
  // The conversation runs in a terminal: the host keeps a copy and runs nothing in it, so what asks the
  // host to work here (a goal, a fork, a schedule, its terminals, its settings) is not offered.
  const mirror = mirrorOf(detail);
  const native = mirror ? null : nativeVendorOf(detail?.provider, detail?.effective_provider, detail?.model);
  // A live link's visitor is not shown the chat's artifacts: they are the operator's, as its notes are.
  const artifactsKey = visit ? null : artifactListKey({ session: id });
  const artifactsAnswer = useQuery<{ artifacts: Artifact[] }>(artifactsKey, { pollMs: 30000, staleMs: 0 }).data;
  const sessionArtifacts = Array.isArray(artifactsAnswer?.artifacts) ? artifactsAnswer.artifacts : artifactsAnswer ? [] : undefined;
  useEvent(["artifact.changed"], () => { if (artifactsKey) invalidate(artifactsKey); }, [artifactsKey]);
  // `translating` is the agent's language while the words are with the translator, "" once they are not;
  // `acked` once the host said it has them, after which only its own list keeps them "translating".
  const [sendingMessages, setSendingMessages] = useState<SendingMessage[]>([]);
  // The streaming turn's state is not React state: a token must repaint the turn it belongs to,
  // not the screen. The components that show it subscribe; everything else never hears about it.
  const liveRef = useRef<LiveStore | null>(null);
  if (!liveRef.current) liveRef.current = createLiveStore();
  const live = liveRef.current;
  const [moving, setMoving] = useState(false);
  const [promoting, setPromoting] = useState(false);
  const [sharing, setSharing] = useState(false);
  const [guesting, setGuesting] = useState(false);
  const { talks: agentTalks, guestHeld, polls: agentPolls, loaded: talksLoaded } = useAgentTalks(id);
  const composer = useRef<ComposerHandle>(null);
  // The right panel: the route carries the open tab and the previewed file for the pane the URL
  // names. Another pane of the split view has no panel while it is not focused: there is one panel
  // column beside the grid, and it is the focused pane's. Phones host it in a sheet.
  const route = useRoute();
  const guest = !!split && !split.focused;
  // Whether the address, the panel's keys and the hash are this chat's: not for a pane of the grid
  // that is not focused, nor for a chat beside a page that has an address of its own.
  const ownsAddress = !guest && !aside;
  // Drawn in a part of the window rather than as the page: a pane of a grid of two or more, or a page's agent.
  const pane = (!!split && !split.alone) || aside;
  // The pane's own header buttons and title handle, while the grid holds other chats too.
  const inGrid = !!split && !split.alone;
  // For the listeners that are set up once and must still know the pane's place when they fire.
  const splitRole = useRef(split);
  splitRole.current = split;
  const guestNow = useRef(guest);
  guestNow.current = guest;
  // A chat drawn inside another (a side chat, the coach's) has the keys only while the chat around it does.
  const outerKeys = useContext(PaneKeys);
  // A pane being watched rather than read repaints its streaming answer eight times a second, not
  // every frame: the words still flow, and the focused pane keeps the frames (see createLiveStore).
  useEffect(() => live.pace(guest ? WATCHED_PACE_MS : 0), [guest, live]);
  const phone = !useMedia("(min-width: 1024px)");
  const panelContext = focus ? focus.kind : main ? "main" : "session";
  // The session's browsers: the Browser tab is offered only once it has had one.
  const browsers = useBrowsers(id ? { session: id } : null);
  // Offered too while the operator's Chrome is connected (or chosen here): the switch lives in the tab.
  const hasBrowser = browsers.groups.length > 0 || !!(browsers.user && (browsers.user.connected || browsers.user.env === "user"));
  // In focus mode the panel's tab is written into the project's own address, so opening the board
  // beside the orchestrator does not leave the project for the agents list. The main chat keeps its
  // panel in orchestration's home for the same reason. Written as the session's plain address, every
  // toggle and tab left orchestration for /app/agents/<main>, drew the Agents column and a second
  // conversation there, and came back once that conversation moved itself home: the whole shell was
  // built twice on each click, and Back stepped through the detour.
  const panelAt = useMemo(
    () => (focus ? (q: Record<string, string | null>) => (focus.kind === "orchestrator" ? projectHome(focus.projectId, q) : projectSessionPath(focus.projectId, id, q))
      : main ? (q: Record<string, string | null>) => pathFor("orchestration", null, q)
      : undefined),
    [focus?.projectId, focus?.kind, id, main],
  );
  const tabsNow = useRef<PanelTab[]>([]);
  const panel = usePanel(id, sessionBase(id), { route: !ownsAddress || embedded || bare || visit ? null : route.query, guest, context: panelContext, at: panelAt, closed: embedded || bare, shown: () => tabsNow.current });
  // The side chats beside this chat (sidechat/SideChats.tsx): the prompt coach, with the draft it was
  // opened on, and the side question (/btw), with what was asked. `raise` and `ask` change with each press
  // and each /btw, which brings the chat forward. They belong to this chat and close when the chat changes.
  const [coach, setCoach] = useState<CoachOpen | null>(null);
  const [btw, setBtw] = useState<BtwOpen | null>(null);
  const [sideActive, setSideActive] = useState<SideChatKind>("coach");
  const [sideMode, setSideMode] = useState<SideChatMode>("docked");
  // The panel's lower part, where a docked side chat is drawn, while the panel is drawn with one.
  const [sideSlot, setSideSlot] = useState<HTMLDivElement | null>(null);
  // A side chat opens in the panel's lower half, opening the panel when it was closed (and closing it
  // again with the last side chat, as it was found); one already open stays where the operator put it,
  // and the other joins it as a second tab.
  const sideOpenedPanel = useRef(false);
  useEffect(() => { setCoach(null); setBtw(null); sideOpenedPanel.current = false; }, [id]);
  const showSide = (kind: SideChatKind) => {
    setSideActive(kind);
    const mode = coach || btw ? sideMode : "docked";
    setSideMode(mode);
    if (!phone && mode !== "floating" && panel.state.tab === null) {
      sideOpenedPanel.current = true;
      panel.toggle();
    }
  };
  const openCoach = (draft: string) => {
    setCoach((open) => ({ draft: open?.draft ?? draft, raise: (open?.raise ?? 0) + 1 }));
    showSide("coach");
  };
  const [research, setResearch] = useState<{ session: string; run: string } | null>(null);
  const canResearch = !(bare || embedded || visit || mirror || !detail || isPrivate(detail) || detail.subagent_of || detail.prompt_coach_of || detail.btw_of);
  const researchState = useResearch(canResearch ? id : "", research?.session === id ? research.run : undefined);
  const researchRun = researchState.run;
  const researchStatus = researchRun?.delivered ? "" : researchRun?.status;
  useEffect(() => {
    const arriving = takeResearch(id);
    if (arriving) setResearch(arriving);
  }, [id]);
  const openBtw = (question: string, prefill?: string) => {
    setBtw((open) => ({ question, prefill, ask: (open?.ask ?? 0) + 1 }));
    showSide("btw");
  };
  const closeSide = (kind: SideChatKind) => {
    if (kind === "coach") setCoach(null);
    else setBtw(null);
    if (kind === "coach" ? btw : coach) {
      setSideActive(kind === "coach" ? "btw" : "coach");
      return;
    }
    if (sideOpenedPanel.current && sideMode !== "floating" && panel.state.tab !== null) panel.close();
    sideOpenedPanel.current = false;
    // The keyboard goes back to the chat's own composer, where it was before the side chat took it; a
    // phone's would raise its keyboard under a sheet that is closing.
    if (!phone) composer.current?.focus();
  };
  // A pane of the split view keeps its side chats while another pane has the focus: a docked one waits,
  // still alive, out of sight (the one panel column is the focused pane's), a detached window stays on
  // the screen. When the focus comes back the docked one is in the panel again, so the panel opens for it
  // if the focus brought none along.
  const wasGuest = useRef(guest);
  useEffect(() => {
    const regained = wasGuest.current && !guest;
    wasGuest.current = guest;
    if (regained && !phone && (coach || btw) && sideMode !== "floating" && panel.state.tab === null) panel.toggle();
  }, [guest]);
  // The words a side question's composer was handed (`draft`), put in once per `n`, once it is drawn.
  const drafted = useRef(0);
  useEffect(() => {
    if (!draft || draft.n === drafted.current || detail?.id !== id || !composer.current) return;
    drafted.current = draft.n;
    composer.current.replace(draft.text);
  }, [draft, detail?.id, id]);
  // An ordinary session's side questions decide whether it has a Questions tab at all, so they are read
  // before the tabs are; the orchestrator's and the main chat's lists are read below, with their scope.
  const sideWaiting = useQuestions(panelContext === "session" && !bare ? { sessionId: id } : null).questions?.length ?? 0;
  // The answer whose sources the panel shows; null shows the newest answer that has any, which is
  // what an address naming the tab opens to after a reload.
  const [sourcesOf, setSourcesOf] = useState<string | null>(null);
  const openSources = useCallback((turnKey: string) => {
    setSourcesOf(turnKey);
    panel.open("sources");
  }, [panel.open]);
  // Whether the chat has a Changes tool at all is the detail's `repository`, read from the folder's
  // HEAD file; the changes themselves (git, through the folder's terminal daemon) are read only once the
  // tool is open, and then also feed the Overview's row.
  const hasChanges = detail?.repository === true;
  const chatChanges = useChatChanges(id && !visit && !bare && !embedded && hasChanges && panel.state.open.includes("changes") ? id : null, detail?.status);
  // The chat's own board is a tab of an ordinary chat and the main chat; an orchestrator's and a member's
  // Board tab is their project's. A guest's visit, a prompt coach's and a side question's chat have none.
  const boardOffered = !visit && !mirror && !bare && !embedded && panelContext !== "orchestrator" && panelContext !== "member";
  const panelTabs = tabsNow.current = tabsFor(panelContext, { mirror: !!mirror, research: !!researchRun || panel.state.tab === "research", approvals: (detail?.waiting?.length ?? 0) > 0 || panel.state.tab === "approvals", board: boardOffered, changes: hasChanges, browser: hasBrowser || panel.state.tab === "browser", preview: panel.state.stack.length > 0, subagents: (detail?.subagents?.length ?? 0) > 0 || panel.state.tab === "subagents", questions: sideWaiting > 0 || panel.state.tab === "questions", sources: sourcesOf !== null || panel.state.tab === "sources", agents: agentTalks.length > 0 || guestHeld.length > 0 || panel.state.tab === "agents", artifacts: !!sessionArtifacts?.length || panel.state.tab === "artifacts" });
  // A conversation with another agent that starts, a reply that comes, a message that waits for the operator:
  // the Agents tab opens on that change, once. A phone opens no sheet over the chat for it, as it opens none
  // for a subagent; the approval sits over the composer there and the tab is a tile.
  const talksWaiting = agentsWaiting(agentTalks, guestHeld);
  const openAgents = useCallback(() => panel.open("agents"), [panel.open]);
  useAgentsAutoOpen(id, agentTalks, talksLoaded, !phone && !embedded && !bare && ownsAddress, openAgents);
  const browserShown = pipGroup(browsers.groups);
  const runningSubagents = detail?.subagents?.filter((child) => child.running).length ?? 0;
  // What the chat and its helpers put on the board. A helper's own chat reads its leader's board (the
  // host answers with it), and it cannot name the leader's other helpers, so it hears every task event.
  const boardFamily = useMemo(() => (detail?.subagent_of ? [] : [id, ...(detail?.subagents ?? []).map((child) => child.session_id)]), [id, detail?.subagent_of, detail?.subagents]);
  const chatBoard = useChatBoard(id && !visit && !bare && !embedded ? id : null, boardFamily);
  const boardFigures = boardTally(chatBoard.tasks);
  // Every way the conversation names a helper — its SubAgent step, its report, the reminder about the
  // idle ones — opens it here, beside the leader, rather than taking the leader off the screen.
  const subagentsNow = useRef(detail?.subagents);
  subagentsNow.current = detail?.subagents;
  const openSubagentRef = useCallback((ref: { id?: string; name?: string } | null) => {
    if (!ref) return panel.openSubagent(null);
    const child = subagentIdFor(subagentsNow.current ?? [], ref);
    if (child) panel.openSubagent(child);
    else toast(t("subagents.gone"));
  }, [panel.openSubagent, toast]);
  const openBrowser = useCallback(() => panel.open("browser"), [panel.open]);
  useFirstOpenToast(browsers.groups, phone && panel.state.tab !== "browser", openBrowser);
  const orchestrating = focus?.kind === "orchestrator";
  // A link from before orchestration mode, a notification or the palette may name an orchestrated
  // session by its plain address; only the session itself says where it belongs, so the move waits
  // for it. The address is replaced, so Back does not return to the plain one and move again.
  const mainSession = useMain(leaveForOrchestration).data?.session_id;
  const orchestrationPath = leaveForOrchestration && detail ? orchestrationPathOf(detail, mainSession) : null;
  useEffect(() => {
    if (orchestrationPath) navigate(orchestrationPath + window.location.search, { replace: true, keepHash: true });
  }, [orchestrationPath]);
  const staffName = useMember(focus && detail?.staff ? detail.staff.id : null).data?.name ?? "";
  // The orchestrator's file pane opens the project's folders and, read-only, each staff member's
  // worktree, where their work stays until it is merged. The listing is read again whenever the Files
  // tab opens, since a member may have started a worktree since the last look.
  const worktrees = useQuery<WorktreeListing>(orchestrating ? worktreesKey(focus!.projectId) : null, { staleMs: 5000 });
  const filesOpen = panel.state.tab === "files";
  useEffect(() => {
    if (orchestrating && filesOpen) void worktrees.refresh();
  }, [orchestrating, filesOpen]); // eslint-disable-line react-hooks/exhaustive-deps -- refresh follows its key
  const stagedFolders = useMemo(
    () => (orchestrating ? worktreeFolders(worktrees.data, detail?.folders ?? NO_FOLDERS, detail?.project?.folders ?? []) : NO_FOLDERS),
    [orchestrating, worktrees.data, detail?.folders, detail?.project?.folders],
  );
  // The worktrees follow the project's folders in the pane's switch. The chat's file cards read the
  // same list, and placeOf picks the innermost folder holding a path, so a file a member wrote opens
  // from that member's worktree rather than from the project folder around it.
  const paneFolders = useMemo(() => (stagedFolders.length ? [...(detail?.folders ?? NO_FOLDERS), ...stagedFolders] : detail?.folders ?? NO_FOLDERS), [stagedFolders, detail?.folders]);
  // What waits for the operator: the orchestrator's project's list, every project's in the main chat,
  // or an ordinary session's own side questions. The cards live in the panel's Questions tab; the
  // chat carries one line that opens it.
  const sideQuestions = panelContext === "session";
  const questionScope = useMemo<QuestionScope | null>(() => (orchestrating ? { projectId: focus!.projectId } : main ? "all" : sideQuestions ? { sessionId: id } : null), [orchestrating, focus?.projectId, main, sideQuestions, id]);
  const questions = useQuestions(questionScope);
  // An answered side question still with the translator stays on the list, as translating; it no longer
  // waits for the operator, so it is not counted.
  const waiting = questions.questions?.filter((q) => !q.translating).length ?? 0;
  // A session's side questions have a tab only while some wait (or the tab is open, so the cards just
  // answered can say so before they go); the orchestrator's and the main chat's lists always do.
  const questionsShown = !!questionScope && (!sideQuestions || panelTabs.includes("questions"));
  // A direct question already has an actionable line beside the composer. Its generic goal alert
  // used to add a second amber callout and another Open button for the same decision.
  const showGoalLine = questions.questions?.length === 0 || (questions.questions === null && Boolean(questions.error));
  // In the orchestrator's chat anything can be answered: the quote waits over the composer, which
  // takes the focus so the operator types the answer straight away.
  const focusChat = useMemo<FocusChat | null>(() => (focus ? {
    projectId: focus.projectId, orchestrator: orchestrating, toast,
    reply: orchestrating ? (target) => { setReply(id, target); composer.current?.focus(); } : undefined,
  } : null), [focus?.projectId, orchestrating, toast, id]);
  const body = useRef<HTMLDivElement>(null);
  // The panel stands beside the whole chat, its header included, so its width is the chat's to hold.
  const chatBox = useRef<HTMLDivElement>(null);
  // In the split view the panel stands beside the whole grid, and the grid is what it is measured against.
  const [panelPx, dragPanel] = usePanelWidth(split ? split.panelArea : chatBox);
  // The grid draws one panel column beside all its panes; the focused pane says when it is open.
  const reportPanel = split?.focused ? split.onPanel : null;
  useEffect(() => {
    reportPanel?.(panel.state.tab, panel.state.expanded);
  }, [reportPanel, panel.state.tab, panel.state.expanded]);
  // The session's terminals: the dock under the conversation on a desktop, a sheet and a full-screen
  // view on a phone. Listed here because the header's button, the dock and the delete dialog all count them.
  const sessionTerminals = useSessionTerminals(id);
  // The Details section a chip, the strip or a menu item asked for, with a counter so asking for the same
  // section again (after going back to the list) opens it again.
  const [detailsFocus, setFocusRequest] = useState<{ page: string; n: number } | null>(null);
  const setDetailsFocus = useCallback((page: string) => setFocusRequest((was) => ({ page, n: (was?.n ?? 0) + 1 })), []);
  // The session's folder carried between the host and the container, from the session's menu.
  const [movingFolder, setMovingFolder] = useState(false);
  const [editingTitle, setEditingTitle] = useState<string | null>(null);
  // The phone's sheets: the ⋮ menu and the three it leads to that the desktop shows in place.
  const [phoneSheet, setPhoneSheet] = useState<"menu" | "search" | "rename" | null>(null);
  // The Computer control: its sheet is opened from the header's button or the phone's menu, and the
  // state behind both is drawn only in the native application.
  const [computerOpen, setComputerOpen] = useState(false);
  // A chat started from New chat in Computer mode arrives with its sheet open, to say what it may control.
  useEffect(() => { if (takeComputerSheet(id)) setComputerOpen(true); }, [id]);
  const computer = useComputer(id, computerOpen);
  // The guessed next message the composer offers once an answer has settled; empty when there is none.
  const [suggestion, setSuggestion] = useState("");
  useEffect(() => setSuggestion(""), [id]);
  const [commands, setCommands] = useState<SlashCommand[]>([]);
  const [skills, setSkills] = useState<SkillEntry[]>([]);
  const [commandResult, setCommandResult] = useState<{ line: string; text: string } | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const userScrolling = useRef(false);
  /** Where the list was at the last scroll event: a move up from here is the reader leaving the end. */
  const lastTop = useRef(0);
  /** The line the reader just opened or closed, and where it was on the screen, for a moment after. */
  const opened = useRef<OpenedLine | null>(null);
  const [atBottom, setAtBottom] = useState(true);
  const [preview, setPreview] = useState<PreviewSource | null>(null);
  const [gallery, setGallery] = useState<{ items: HostSource[]; index: number } | null>(null);
  const [filesGeneration, setFilesGeneration] = useState(0);
  const [receipt, setReceipt] = useState<string | null>(null);
  // The job the Jobs tab shows in place of its list; another chat starts on the list.
  const [jobOpen, setJobOpen] = useState<string | null>(null);
  useEffect(() => setJobOpen(null), [id]);
  const [providerUsage, setProviderUsage] = useState<ProviderUsage | null>(null);
  const [schedules, setSchedules] = useState<Schedule[]>([]);
  const [asr, setAsr] = useState<AsrStatus | null>(null);
  const [snapshots, setSnapshots] = useState<SessionCheckpoints | null>(null);
  // What the host is holding for the running agent: follow-ups for the end of the turn, steers for
  // its next model call. `none` is a host without the route: the cards are simply not drawn, and the
  // route is not asked again.
  const [queuedInput, setQueuedInput] = useState<QueuedMessage[]>([]);
  const steerRoute = useRef<"unknown" | "ok" | "none">("unknown");
  // The refused calls the operator has answered here, by call id, so the dock does not offer them
  // twice; a later refusal of the same action is a new call and is offered (see `pendingApproval`).
  const [seenCalls, setSeenCalls] = useState<Set<string>>(() => new Set());
  // How fast each run generated, by run id, kept across reads (see `mergeSpeeds`).
  const [speeds, setSpeeds] = useState<Record<string, RunSpeed>>(NO_SPEEDS);

  async function loopAction(a: string) {
    try {
      await api.post(`/api/sessions/${id}/loop/action`, { action: a });
      load(true);
    } catch (e) {
      toast(errorText(e));
    }
  }


  // One click and no confirmation: the operator's choice. The header's BYPASS mark comes with the reload.
  async function setBypass(on: boolean) {
    try {
      await api.post(`/api/sessions/${id}/bypass`, { on });
      load();
    } catch (e) {
      toast(errorText(e));
      load();
    }
  }

  async function chooseAgentLang(choice: AgentLangChoice) {
    try {
      const translation = await api.post<SessionTranslation>(`/api/sessions/${id}/language`, { agent: choice.agent });
      setDetail((previous) => (previous ? { ...previous, translation } : previous));
    } catch (e) {
      toast(errorText(e));
      load();
    }
  }

  async function setYagni(on: boolean) {
    try {
      await api.post(`/api/sessions/${id}/yagni`, { on });
      load();
    } catch (e) {
      toast(errorText(e));
      load();
    }
  }

  // Existing snapshots describe which files can be restored; deleting history never creates one.
  const readSnapshots = useCallback(async () => {
    try {
      setSnapshots(await api.get<SessionCheckpoints>(`/api/sessions/${id}/checkpoints`));
    } catch {
      setSnapshots(null);
    }
  }, [id]);

  const turnAction = useCallback(
    async (kind: "revert" | "fork" | "retry", seq: number) => {
      // Every way in (the answer's row, the failed run's button, the phone's menu) ends here, so a native
      // chat refuses here once with the reason rather than in each of them.
      if (native) {
        toast(t("native.history.off", { vendor: vendorName(native) }));
        return;
      }
      try {
        if (kind === "retry") {
          if (busyRef.current) {
            toast(t("session.stopfirst"));
            return;
          }
          if (!(await confirmAsync(t("session.retry.title"), { body: t("session.retry.body"), action: t("turn.retry"), danger: true }))) return;
          const result = await api.post<{ seq: number; through: number }>(`/api/sessions/${id}/retry`, { seq });
          cutMessages(result.seq, result.through);
          stick.current = true;
          load();
          return;
        }
        if (kind === "revert") {
          // With snapshots off — which is a project's default — there is nothing to put the files
          // back from, and the operator should read that before clicking rather than in the toast after.
          const noSnapshots = detail?.project?.settings.snapshots === false;
          const body = t(noSnapshots ? "session.revert.body.nosnapshots" : "session.revert.body");
          if (!(await confirmAsync(t("session.revert.title"), { body, action: t("session.revert.action"), danger: true }))) return;
          // Read before the cut removes it: the reverted message goes back into the composer, so
          // undoing a turn to reword it does not mean typing it again from memory.
          const reverted = msgs.current.find((m) => m.seq === seq && m.role === "user");
          const r = await api.post<{ seq: number; through: number; dropped: number; workspace_restored: boolean; untouched: string[] }>(`/api/sessions/${id}/revert`, { seq });
          cutMessages(r.seq, r.through);
          const words = reverted ? withoutAttachedList(reverted.text).trim() : "";
          if (words) composer.current?.insert(words, !phone);
          // The messages are gone from the screen; repositories the revert left alone show nowhere else.
          if (r.workspace_restored && r.untouched.length) toast(plural("session.reverted", r.dropped, { ws: t("session.reverted.ws.nested", { n: r.untouched.length }) }));
          void readSnapshots();
        } else {
          const r = await api.post<{ id: string; title: string; messages: number }>(`/api/sessions/${id}/fork`, { seq });
          // The copy opens nowhere by itself, so the way to it stays, as a button rather than a remark.
          actionToast(t("session.fork.done", { title: r.title, n: r.messages }), onOpen ? { action: { label: t("common.open"), run: () => onOpen(r.id) } } : {});
        }
        load();
      } catch (e) {
        toast(errorText(e));
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [id, toast, readSnapshots, detail?.project?.settings.snapshots, phone, native],
  );

  const [offline, setOffline] = useState(false);
  // What the screen holds, kept where code can read it without waiting for a render: a merge has to
  // decide whether the history has a hole in it before React gets to the next commit.
  const msgs = useRef<MessageView[]>([]);
  // Reads overlap — an event read and the safety-net poll — and they come back in whatever order the
  // network gives them. Only the newest one is allowed to land, so a slow older answer cannot put an
  // older status back on the screen.
  const readSeq = useRef(0);
  const historyReadSeq = useRef(0);
  function cutMessages(seq: number, through: number) {
    // The upper bound matters: retry may already have persisted its new answer before HTTP returns.
    historyReadSeq.current = ++readSeq.current;
    msgs.current = msgs.current.filter((m) => m.seq == null || m.seq < seq || m.seq > through);
    setDetail((previous) => previous ? { ...previous, messages: msgs.current } : previous);
  }
  const load = useCallback(
    async (quiet = false) => {
      const mine = ++readSeq.current;
      try {
        const next = await api.get<SessionDetail>(`/api/sessions/${id}`);
        if (mine !== readSeq.current) return;
        // The older pages the reader went back to stay; see `withOlder`.
        msgs.current = withOlder(msgs.current, next.messages);
        historyReadSeq.current = mine;
        setSpeeds((held) => mergeSpeeds(held, next.run_speeds));
        setDetail({ ...next, messages: msgs.current });
        setOffline(false);
      } catch (e) {
        // A pane of the split view whose chat the host no longer has (deleted while the window was
        // closed, or by another window) closes, rather than standing as an empty conversation.
        if (e instanceof ApiError && e.status === 404 && splitRole.current && !splitRole.current.alone) {
          splitRole.current.onClose();
          return;
        }
        // Timers and the event stream retry by themselves: one banner in the header, not a toast every few seconds.
        setOffline(true);
        if (!quiet) toast(errorText(e));
      }
    },
    [id, toast],
  );

  // A different session is a different conversation: nothing the last one held may be folded into it,
  // and an answer still on its way belongs to the one that was left.
  useEffect(() => {
    msgs.current = [];
    setSpeeds(NO_SPEEDS);
    setSendingMessages([]);
    historyReadSeq.current = ++readSeq.current;
    return () => forgetDisclosed(id);
  }, [id]);

  // A run changes the end of the conversation and nothing else, so a run's events are answered by
  // reading the end of it. `TAIL_AFTER_EVENT` messages is more than a round adds; when it turns out
  // not to reach what the screen already holds, `reconcile` says so and the whole thing is re-read.
  const refresh = useCallback(
    async (kind: "tail" | "state") => {
      const mine = ++readSeq.current;
      try {
        const next = await api.get<SessionDetail>(`/api/sessions/${id}?tail=${kind === "tail" ? TAIL_AFTER_EVENT : 1}`);
        if (kind === "state" && mine !== readSeq.current) return;
        if (kind === "tail" && mine < historyReadSeq.current) return;
        setOffline(false);
        setSpeeds((held) => mergeSpeeds(held, next.run_speeds));
        if (kind === "state") {
          setDetail((prev) => (prev ? { ...next, messages: prev.messages } : next));
          return;
        }
        const merged = reconcile(msgs.current, next.messages);
        if (merged.gap) {
          await load(true);
          return;
        }
        msgs.current = merged.messages;
        historyReadSeq.current = mine;
        // A later status-only poll must not discard a completed history read: that used to
        // leave the preceding run as the streaming base after a long run finished.
        setDetail((prev) => (prev ? { ...(mine === readSeq.current ? next : prev), messages: merged.messages } : next));
      } catch (e) {
        setOffline(true);
        void e;
      }
    },
    [id, load],
  );

  // Events arrive in bursts — a message ends, the state changes, the run settles — and one read
  // answers all of them.
  const queued = useRef<{ timer: number; kind: "tail" | "state" } | null>(null);
  const refreshSoon = useCallback(
    (kind: "tail" | "state") => {
      const pendingRead = queued.current;
      if (pendingRead) {
        if (kind === "tail") pendingRead.kind = "tail";
        return;
      }
      const timer = window.setTimeout(() => {
        const wanted = queued.current?.kind ?? kind;
        queued.current = null;
        void refresh(wanted);
      }, EVENT_COALESCE_MS);
      queued.current = { timer, kind };
    },
    [refresh],
  );
  useEffect(() => () => {
    if (queued.current) window.clearTimeout(queued.current.timer);
    queued.current = null;
  }, [id]);

  // Older messages, when the reader scrolls past the top of what was loaded. The API may not take
  // the cursor yet, in which case it answers with the tail it always answers with — that is not an
  // older page, and asking again would only repeat it, so the screen stops asking.
  const [older, setOlder] = useState<"more" | "loading" | "done">("more");
  /** How far the reader was from the end when an older page went in, so they stay where they were. */
  const keepFromEnd = useRef<number | null>(null);
  /** One page at a time: the rendered range asks as often as the reader scrolls. */
  const olderBusy = useRef(false);
  const loadOlder = useCallback(async () => {
    const oldest = detail?.messages[0]?.seq;
    if (oldest == null || oldest <= 0) {
      setOlder("done");
      return;
    }
    if (olderBusy.current) return;
    olderBusy.current = true;
    setOlder("loading");
    try {
      const page = await api.get<SessionDetail>(`/api/sessions/${id}?before=${oldest}&tail=${OLDER_PAGE}`);
      if (!isOlderPage(page.messages, oldest)) {
        setOlder("done");
        return;
      }
      const el = scroller.current;
      keepFromEnd.current = el ? el.scrollHeight - el.scrollTop : null;
      msgs.current = prepend(msgs.current, page.messages);
      setSpeeds((held) => mergeSpeeds(held, page.run_speeds));
      setDetail((prev) => (prev ? { ...prev, messages: msgs.current } : prev));
      setOlder(page.messages.length < OLDER_PAGE ? "done" : "more");
    } catch {
      setOlder("more");
    } finally {
      olderBusy.current = false;
    }
  }, [id, detail?.messages]);

  useEffect(() => {
    load();
    api.get<SlashCommand[]>("/api/commands").then(setCommands).catch(() => setCommands([]));
    api.get<SkillEntry[]>("/api/skills").then(setSkills).catch(() => setSkills([]));
    api.get<AsrStatus>("/api/asr").then(setAsr).catch(() => setAsr(null));
    readSnapshots();
  }, [load, readSnapshots]);

  // The scheduled tasks that belong to this session: created from it, aimed at it, or running in it now.
  const loadSchedules = useCallback(() => {
    api
      .get<Schedule[]>("/api/schedules")
      .then((all) => setSchedules(all.filter((x) => x.target_session === id || x.created_by_session === id || x.active_session_id === id)))
      .catch(() => undefined);
  }, [id]);
  // Not for a live link's visitor: the list is the whole installation's, filtered here, and the door
  // opens nothing that names no session.
  useEffect(() => {
    if (visit) return;
    loadSchedules();
    const t = setInterval(loadSchedules, 60000);
    return () => clearInterval(t);
  }, [loadSchedules, visit]);

  // Usage of the provider the session talks to: a subscription's windows, or the day's metered spend.
  const provider = detail?.provider ?? "";
  const activeAccount = detail?.account || detail?.account_default || "";
  // A visitor is not shown the operator's account: its windows and spend are not the link's to read.
  useEffect(() => {
    if (!provider || visit) return;
    let gone = false;
    const qs = new URLSearchParams();
    if (activeAccount) qs.set("account", activeAccount);
    if (id) qs.set("session_id", id);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    const pull = () =>
      api
        .get<ProviderUsage>(`/api/usage/provider/${encodeURIComponent(provider)}${suffix}`)
        .then((u) => !gone && setProviderUsage(u))
        .catch(() => undefined);
    pull();
    const t = setInterval(pull, 60000);
    return () => {
      gone = true;
      clearInterval(t);
    };
  }, [id, provider, activeAccount, detail?.usage.c, visit]);

  // The card's run and delete are the schedule commands the Schedules dialog sends, revision and
  // command identity included. The card used to call `/api/schedules/{id}/run` and `DELETE
  // /api/schedules/{id}`, routes that left when schedules became revisioned recurring work; every press
  // answered 404 and the toast read "Not Found" for a schedule that plainly existed.
  const scheduleCommands = useScheduleActions(toast, undefined);
  async function scheduleAction(sc: Schedule, action: "run" | "delete") {
    if (action === "delete") {
      if (!(await confirmAsync(t("session.sched.delete.title", { name: sc.name })))) return;
      await scheduleCommands.remove(sc);
    } else {
      await scheduleCommands.runNow(sc);
    }
    loadSchedules();
  }

  const status = (detail?.status ?? "idle") as Status;
  const busy = status === "running" || status === "waiting";
  // The run is over, its answer is on the screen, and behind it the snapshot of the turn and the
  // handover to the other fronts are still being written. Not a run — nothing is being generated,
  // and the composer is open — but not nothing either: it is exactly the window in which an undo
  // waits for the files and a restart is refused, and drawing it as fully idle is what made both
  // of those read as the app misbehaving. The host says so twice, once to raise it and once to
  // take it away; between the two this is what there is to show.
  const saving = !busy && !!detail?.housekeeping;
  const compacting = detail?.compacting ?? null;
  // The summary written ahead of the trigger: shown beside whatever the session is doing, never in its place.
  const ahead = !compacting ? detail?.compaction_background ?? null : null;
  const busyRef = useRef(busy);
  busyRef.current = busy;

  // What the host is holding for the running agent. Read when a run begins and after every message
  // this screen queues; kept current from the stream, which carries the whole queue in each event.
  const loadQueued = useCallback(async () => {
    if (steerRoute.current === "none") return;
    try {
      const raw = await api.get<unknown>(`/api/sessions/${id}/steer`);
      steerRoute.current = "ok";
      setQueuedInput(readQueued(raw));
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) steerRoute.current = "none";
      setQueuedInput([]);
    }
  }, [id]);
  useEffect(() => {
    steerRoute.current = "unknown";
    setQueuedInput([]);
  }, [id]);
  useEffect(() => {
    if (busy) void loadQueued();
    else setQueuedInput([]);
  }, [busy, loadQueued]);
  // Taking a waiting message back. The host's receipt decides: 200 is withdrawn, and then the card and
  // the bubble this device drew while sending it both go — the bubble once stayed, waiting for a
  // transcript row a withdrawn message never gets, and read as a message sent. 409 is the message
  // having reached the agent first: its card goes with the re-read and its row arrives as delivered.
  // `edit` brings the words back into the field, which is what changing a waiting message is.
  const takeBack = useCallback(
    async (message: QueuedMessage, edit: boolean) => {
      try {
        const r = await api.delete<{ message?: unknown }>(`/api/sessions/${id}/steer/${encodeURIComponent(message.id)}`);
        setQueuedInput((q) => q.filter((x) => x.id !== message.id));
        setSendingMessages((current) => current.filter((pending) => pending.id !== message.id));
        if (edit) {
          const back = readReturned([r?.message])[0] ?? { id: message.id, text: message.text, files: message.files };
          composer.current?.insert(back.text);
          // The words are back in the field; the files are not, and only this says so.
          if (back.files.length) toast(t("composer.steer.edit.files", { names: back.files.join(", ") }));
        }
      } catch (e) {
        const detail = e instanceof ApiError ? String(e.message || "") : "";
        toast(e instanceof ApiError && e.status === 409 ? t(detail.includes("no longer waiting") ? "composer.steer.missing" : "composer.steer.gone") : errorText(e));
        void loadQueued();
      }
    },
    [id, toast, loadQueued],
  );
  const withdraw = useCallback((message: QueuedMessage) => takeBack(message, false), [takeBack]);
  const editQueued = useCallback((message: QueuedMessage) => takeBack(message, true), [takeBack]);
  // A stop, a revert or a clear handed the waiting messages back unsent: their words go into the
  // field, after whatever the operator is writing, and the files are named, since they cannot come
  // back by themselves.
  const takeReturned = useCallback(
    (items: ReturnedMessage[], cause: unknown) => {
      const draft = returnedDraft(items);
      if (draft) composer.current?.insert(draft, false);
      const files = items.flatMap((m) => m.files);
      toast(t(returnedNoticeKey(cause, files.length > 0), { names: files.join(", ") }));
    },
    [toast],
  );
  // A follow-up the operator decides should not wait for the turn to end: the host moves it to the
  // steer queue, and the card stays, saying it is now read at the next step.
  const steerNow = useCallback(
    async (message: QueuedMessage, interrupt = false) => {
      try {
        await api.post(`/api/sessions/${id}/steer/${encodeURIComponent(message.id)}${interrupt ? "?interrupt=true" : ""}`, {});
        setQueuedInput((q) => q.map((x) => (x.id === message.id ? { ...x, kind: "steer" } : x)));
      } catch (e) {
        toast(e instanceof ApiError && e.status === 409 ? t("composer.steer.gone") : errorText(e));
        void loadQueued();
      }
    },
    [id, toast, loadQueued],
  );

  // A tool call the policy refused, waiting on the operator: the dock above the pill offers it once.
  const ownApproval = useMemo(
    () => pendingApproval(detail?.messages ?? [], seenCalls, { open: detail?.open_approvals, runId: detail?.run_id }),
    [detail?.messages, seenCalls, detail?.open_approvals, detail?.run_id],
  );
  // What waits on the operator here and in every helper under this chat, as the host lists it. The card
  // offers this chat's own refusal first, else the newest request of the list: a helper's request is
  // refused in the helper's conversation, which this screen never reads, so only the host can say it.
  const waitingRequests = detail?.waiting ?? [];
  // The helpers that wait on the operator, by session: their cards in the Subagents tab say so.
  const asksByHelper = useMemo(() => {
    const out: Record<string, number> = {};
    for (const r of detail?.waiting ?? []) if (r.asker.kind !== "self") out[r.asker.session_id] = (out[r.asker.session_id] ?? 0) + 1;
    return out;
  }, [detail?.waiting]);
  const approval = useMemo(
    () => waitingApproval(ownApproval, detail?.waiting, id, seenCalls),
    [ownApproval, detail?.waiting, id, seenCalls],
  );
  // A request answered somewhere else — another device, Telegram, the Chrome panel — or closed by the
  // host leaves this screen at once: the session's own stream does not carry the answer, and an idle
  // screen reads nothing on its own. A new request has the end of the conversation read, not only the
  // host's list of open keys: the list alone named a key whose refusal this screen had not read yet,
  // and the dock waited for the next step of the run to show it.
  useEvent(["permission.pending", "permission.resolved", "approvals.changed"], (event) => {
    if (event.session_id !== id) return;
    // A helper's request opened or closed under this chat: the host's list is read again. The helper's
    // own events name the helper, and the host adds this one for the chat above it.
    if (event.type === "approvals.changed") {
      refreshSoon("state");
      return;
    }
    if (event.type === "permission.resolved") {
      const key = String(event.payload.request_id ?? "");
      setDetail((prev) => (prev?.open_approvals?.includes(key) ? { ...prev, open_approvals: prev.open_approvals.filter((k) => k !== key), waiting: prev.waiting?.filter((r) => !(r.key === key && r.owner.session_id === id)) } : prev));
      refreshSoon("state");
      return;
    }
    refreshSoon("tail");
  }, [id, refreshSoon]);
  useAnsweredInTerminal(id, toast);
  // A remote chat's computer connecting, dropping, being renamed or holding the turn changes the
  // header and the paused banner; the host says so on the global stream, and the session's own
  // stream does not. The device's events name the device, not the session.
  const remoteDevice = useRef("");
  remoteDevice.current = detail?.kind === "remote" ? detail.remote?.device_id ?? "" : "";
  // The goal changed on the host — judged, paused, reached, set from Telegram — or a question of its was
  // opened or answered: the strip and the conversation's line are read again.
  useEvent(["session.goal"], (event) => {
    if (event.session_id === id) refreshSoon("tail");
  }, [id, refreshSoon]);
  // The goal's buttons answer with the host's new word: it is put on the screen at once, and the
  // conversation is read again for the line the host wrote about it.
  const goalChanged = useCallback((goal: SessionGoal | null) => {
    setDetail((previous) => (previous ? { ...previous, goal } : previous));
    refreshSoon("tail");
  }, [refreshSoon]);
  useEvent(["session.controlling", "session.mirror", "remote.waiting", "remote.guard", "device.connection", "device.changed"], (event) => {
    const device = String(event.payload?.device_id ?? "");
    if (event.session_id === id || (device && device === remoteDevice.current)) refreshSoon("state");
  }, [id, refreshSoon]);
  const approve = useCallback(
    async (a: Approval) => {
      try {
        await api.post(`/api/sessions/${a.owner ?? id}/policy/grant`, { key: a.key });
        setSeenCalls((k) => new Set(k).add(a.callId).add(requestCallId(a, id)));
      } catch (e) {
        toast(errorText(e));
      }
    },
    [id, toast],
  );
  // What "Allow similar" would grant for the request in the dock, asked of the host because only it
  // still holds the refused call's arguments; the button says it before it is pressed.
  const [similar, setSimilar] = useState<{ key: string; label: string } | null>(null);
  // The MCP server "Allow all from <server>" would allow, asked in the same call.
  const [grantServer, setGrantServer] = useState<{ key: string; name: string } | null>(null);
  const approvalKey = approval?.key ?? "";
  // Asked of the session that owns the request: a helper's family is the helper's.
  const approvalOwner = approval?.owner ?? id;
  useEffect(() => {
    setSimilar(null);
    setGrantServer(null);
    if (!approvalKey) return;
    let gone = false;
    api.get<{ similar?: { label?: unknown } | null; server?: { name?: unknown } | null }>(`/api/sessions/${approvalOwner}/policy/similar/${approvalKey}`)
      .then((r) => {
        const label = r?.similar?.label;
        if (!gone && typeof label === "string" && label) setSimilar({ key: approvalKey, label });
        const name = r?.server?.name;
        if (!gone && typeof name === "string" && name) setGrantServer({ key: approvalKey, name });
      })
      .catch(() => undefined);
    return () => {
      gone = true;
    };
  }, [approvalOwner, approvalKey]);
  const approveSimilar = useCallback(
    async (a: Approval) => {
      try {
        const r = await api.post<{ resolved?: unknown; similar?: { label?: unknown } }>(`/api/sessions/${a.owner ?? id}/policy/grant-similar`, { key: a.key });
        const answered = Array.isArray(r?.resolved) ? r.resolved.filter((k): k is string => typeof k === "string") : [];
        setSeenCalls((k) => new Set(k).add(a.callId).add(requestCallId(a, id)));
        // The other requests the family answered are closed on the host; until the next read says so,
        // they are taken off the list here, so the dock does not move on to one of them.
        if (answered.length) setDetail((prev) => (prev ? { ...prev, open_approvals: (prev.open_approvals ?? []).filter((k) => !answered.includes(k)) } : prev));
      } catch (e) {
        toast(errorText(e));
      }
    },
    [id, toast, similar],
  );
  const approveServer = useCallback(
    async (a: Approval, hours: number) => {
      try {
        const r = await api.post<{ resolved?: unknown }>(`/api/sessions/${a.owner ?? id}/policy/grant-server`, { key: a.key, hours });
        const answered = Array.isArray(r?.resolved) ? r.resolved.filter((k): k is string => typeof k === "string") : [];
        setSeenCalls((k) => new Set(k).add(a.callId).add(requestCallId(a, id)));
        // Every request of this server the grant answered is closed on the host; until the next read
        // says so they leave the list here, so the dock does not move on to one of them.
        if (answered.length) setDetail((prev) => (prev ? { ...prev, open_approvals: (prev.open_approvals ?? []).filter((k) => !answered.includes(k)) } : prev));
      } catch (e) {
        toast(errorText(e));
      }
    },
    [id, toast],
  );
  // Refusing tells the host too, so the request stops being open on every other front that shows it.
  const deny = useCallback(
    async (a: Approval, why = "") => {
      setSeenCalls((k) => new Set(k).add(a.callId).add(requestCallId(a, id)));
      try {
        await api.post(`/api/sessions/${a.owner ?? id}/policy/refuse`, { key: a.key, ...(why ? { feedback: why } : {}) });
      } catch (e) {
        toast(errorText(e));
      }
    },
    [id, toast],
  );

  // The event stream carries every change while a run is active; this is the safety net, not the
  // feed, and it asks what the session is doing — not for the conversation over again.
  useEffect(() => {
    if (!busy) {
      live.reset();
      return;
    }
    const t = setInterval(() => refresh("state"), 20000);
    return () => clearInterval(t);
  }, [busy, live, refresh]);

  // Live events while the screen is open.
  useEffect(() => {
    // Whatever the last stream was in the middle of is over as far as this screen knows when it
    // drops, and a half-written turn kept across the gap would put the cursor back under an answer
    // that finished while the connection was down. The re-read brings back everything that is real.
    // The queue too: a change missed while the stream was down would leave a card for a message the
    // run has read, or none for one that still waits.
    const stop = followSession(id, { handle, onDrop: () => { live.reset(); load(true); if (busyRef.current) void loadQueued(); } });
    function handle(event: string, p: Record<string, any>) {
      const activeRun = live.get().runId;
      if (event === "run_settled" && p.run_id && activeRun && p.run_id !== activeRun) return;
      live.update((s) => liveAfter(s, event, p));
      if (event === "message_start") {
        setSuggestion("");
        // The queue the last run left behind starts the next one without anybody pressing send:
        // the chip says so as the first token arrives, not at the next read.
        // A run that starts also clears the last one's failure: it is being answered, not explained.
        setDetail((prev) => (prev ? { ...prev, run_id: p.run_id || prev.run_id, status: (prev.status === "idle" || prev.status === "failed") ? "running" : prev.status, error: "" } : prev));
        refreshSoon("tail");
      } else if (event === "error") {
        // Keep the provider's reason even when it failed before producing any reply.
        const message = String(p.message ?? "");
        if (message) setDetail((prev) => (prev ? { ...prev, error: message } : prev));
        // A stop a setting answers (a spend cap) offers the way to it in the conversation; the
        // host's notification about the same stop brings the toast.
        const setting = settingRef(p.setting);
        if (setting && message) raiseSettingNotice({ tone: "error", title: t("setting.notice.refused"), body: message, setting, sessionId: id, toast: false });
      } else if (event === "compaction_background") {
        // Not a state change: the session goes on running or waiting while the summary is written.
        setDetail((prev) => (prev ? { ...prev, compaction_background: (p.compaction as Compacting | null) ?? null } : prev));
      } else if (event === "setting_notice") {
        // An auxiliary model was not set or refused. Inline only: the host posts the toast itself.
        const notice = noticeFromEvent(id, p);
        if (notice) raiseSettingNotice({ ...notice, toast: false });
      } else if (event === "message_stop") {
        // The streamed copy is dropped only once the written one is on the screen, so the answer
        // never blinks out and back in. The cursor does not wait for that read — `liveAfter` has
        // already ended the turn — and so the read being slow costs nothing anybody can see.
        const stopped = live.get();
        void refresh("tail").then(() => live.update((s) => s === stopped ? { ...s, text: "", thinking: "" } : s));
      } else if (event === "model_changed") {
        // The header must not wait for the next read to stop naming a model that is not answering:
        // a fallback is at its most confusing in the seconds right after it happens.
        setDetail((prev) =>
          prev
            ? {
                ...prev,
                effective_model: String(p.to ?? ""),
                fallback: p.fallback ? { from: String(p.configured ?? p.from ?? ""), to: String(p.to ?? ""), reason: String(p.reason ?? "") } : null,
              }
            : prev,
        );
      } else if (event === "run_settled") {
        setFilesGeneration((n) => n + 1);
        // The run is over as the host knows it. The chip flips on this event, not on the read it
        // triggers: the read says the same thing a round trip later.
        setDetail((prev) => (prev ? { ...prev, status: p.status === "awaiting" ? "waiting" : p.status === "failed" ? "failed" : "idle", housekeeping: !!p.housekeeping } : prev));
        refreshSoon("tail");
        // The answer has settled: ask once for the operator's likely next message. The host keeps one
        // guess per answer, so the second settle of the same run costs nothing.
        if (p.status === "completed" && !p.housekeeping) {
          void api.get<{ text?: string }>(`/api/sessions/${id}/suggestion`).then((r) => setSuggestion(r.text ?? "")).catch(() => setSuggestion(""));
        }
      } else if (event === "history_cut") {
        cutMessages(Number(p.seq), Number(p.through));
        live.reset();
        void load(true);
      } else if (event === "message_translating") {
        const list = readTranslating(p.translating);
        setDetail((prev) => (prev ? { ...prev, translating: list } : prev));
        const settled = p.settled as { id?: string; kind?: string; text?: string; outcome?: string; state?: string; error?: string } | undefined;
        if (settled?.id && settled.kind === "answer") {
          // The card's answer: it reached the agent and the run goes on, or it came back and the card,
          // which kept what was picked, offers it again. Its words went as written when the translator failed.
          if (settled.outcome === "refused") toast(t("translation.answer.refused", { reason: settled.error ?? "" }));
          else if (settled.state === "failed") toast(t("translation.answer.failed", { reason: settled.error ?? "" }));
          refreshSoon("state");
        } else if (settled?.id && settled.kind === "side") {
          // The Questions tab hears the same outcome on its own events and draws it on the cards.
          refreshSoon("tail");
        } else if (settled?.id) {
          const done = settled.id;
          if (settled.outcome === "refused") {
            // The host could not deliver it after all: the words go back into the field, as a stop's do.
            setSendingMessages((current) => current.filter((m) => m.id !== done));
            if (settled.text) composer.current?.insert(settled.text, false);
            toast(t("translation.out.refused", { reason: settled.error ?? "" }));
          } else {
            // Kept as a plain bubble until its transcript row is read, which a window that opened while it
            // was translating has no bubble of its own for.
            setSendingMessages((current) => current.some((m) => m.id === done)
              ? current.map((m) => (m.id === done ? { ...m, translating: "", acked: true } : m))
              : [...current, { id: done, text: settled.text ?? "", translating: "", acked: true }]);
          }
          void loadQueued();
          refreshSoon("tail");
        }
      } else if (event === "steer_changed") {
        steerRoute.current = "ok";
        setQueuedInput((q) => queuedAfter(q, p));
        const settled = settledIds(p);
        if (settled.length) setSendingMessages((current) => current.filter((pending) => !settled.includes(pending.id)));
        if (p.reason === "returned") takeReturned(readReturned(p.returned), p.cause);
        if (p.reason === "consumed") refreshSoon("tail");
      } else if (event === "compaction_completed" || event === "transcript_note") refreshSoon("tail");
      else if (event === "state_changed" || event === "tool_call_pending") refreshSoon("state");
    }
    return stop;
  }, [id, live, load, loadQueued, refresh, refreshSoon, takeReturned, toast]);

  // The settled conversation, built once per message that lands. A turn whose messages did not
  // change comes back as the same object, so `memo` on the view holds and a streamed token
  // re-renders the turn it belongs to instead of all of them.
  const built = useRef<Turn[]>([]);
  const transcript = useMemo(() => {
    built.current = buildTurns(detail?.messages ?? [], built.current);
    return built.current;
  }, [detail?.messages]);
  useEffect(() => {
    setSendingMessages((current) => current.filter((pending) => !sentMessageReachedTranscript(detail?.messages, pending.id)));
  }, [detail?.messages]);
  // What the receipts under the operator's messages measure "read" against.
  useAnsweredMark(id, detail?.messages, orchestrating);
  const researchId = researchRun?.id;
  const startedAt = instant(researchRun?.started_at);
  const { turns, index: researchIndex } = useMemo(() => {
    if (!researchId) return { turns: transcript, index: -1 };
    if (researchRun?.delivered && !transcript.some(turn => turn.user?.origin === "research:" + researchId))
      return { turns: transcript, index: -1 };
    return researchRows(transcript, researchId, startedAt);
  }, [transcript, researchId, startedAt, researchRun?.delivered]);
  const tail = busy ? liveBase(turns, detail?.run_id) : null;
  const settled = useMemo(() => (tail ? turns.slice(0, -1) : turns), [turns, tail]);
  const cardIndex = researchId && researchIndex >= 0 ? Math.min(researchIndex, settled.length) : -1;
  const turnKeys = useMemo(() => {
    const keys = settled.map(t => t.key);
    if (cardIndex >= 0) keys.splice(cardIndex, 0, "research:" + researchId);
    return keys;
  }, [settled, cardIndex, researchId]);

  // A page of older messages is put in front of everything the reader is looking at, so the screen
  // moves down by its height unless the distance to the end is restored.
  useLayoutEffect(() => {
    const el = scroller.current;
    const keep = keepFromEnd.current;
    if (!el || keep == null) return;
    keepFromEnd.current = null;
    el.scrollTop = el.scrollHeight - keep;
  }, [detail?.messages]);

  // A history short enough to have arrived whole has no page before it: it is never asked for one,
  // and the line that says a page is on its way is not in its way.
  const pageable = older !== "done" && (detail?.messages.length ?? 0) >= OLDER_PAGE;

  // The windowed list says when the oldest turn it holds is on screen. Held in a ref so the list
  // does not re-register its scroll listener every time a message lands.
  const wantOlder = useRef<() => void>(() => undefined);
  useEffect(() => {
    wantOlder.current = () => {
      if (older === "more" && pageable) void loadOlder();
    };
  }, [older, pageable, loadOlder]);
  const onTopOfList = useCallback(() => wantOlder.current(), []);

  // A link to one message (`#m<seq>`) opens the chat at that message however far back it is: the
  // pages before the loaded ones are read until it is among them. An orchestrator's chat runs for
  // weeks, and a link into it that opened at the end was a link to nothing.
  const anchor = useAnchor();
  const windowHandle = useRef<WindowedHandle | null>(null);
  /** The message the chat was last taken to, so that a render does not take the reader there again. */
  const anchored = useRef<number | null>(null);
  /** Each jump is numbered; one that finishes after a newer one was asked for is dropped. */
  const jumps = useRef(0);
  /** Where to go once the pages are in: a seq, or -1 for the top of what could be read. */
  const [target, setTarget] = useState<{ seq: number; jump: number } | null>(null);
  const [unreached, setUnreached] = useState<"far" | "gone" | null>(null);
  const reach = useCallback(
    async (seq: number, current: () => boolean): Promise<"here" | "far" | "gone"> => {
      for (let pages = 0; ; pages++) {
        const oldest = msgs.current[0]?.seq;
        if (oldest == null) return "gone";
        if (oldest <= seq) return "here";
        if (pages >= ANCHOR_PAGES) return "far";
        // One page at a time, shared with the reader's own scrolling up: the same page read twice
        // at once would be put in front of the history twice.
        while (olderBusy.current) {
          await new Promise((resolve) => window.setTimeout(resolve, 50));
          if (!current()) return "far";
        }
        if (msgs.current[0]?.seq !== oldest) continue;
        olderBusy.current = true;
        setOlder("loading");
        try {
          const page = await api.get<SessionDetail>(`/api/sessions/${id}?before=${oldest}&tail=${OLDER_PAGE}`);
          if (!isOlderPage(page.messages, oldest)) {
            setOlder("done");
            return "gone";
          }
          msgs.current = prepend(msgs.current, page.messages);
          setDetail((prev) => (prev ? { ...prev, messages: msgs.current } : prev));
          setOlder(page.messages.length < OLDER_PAGE ? "done" : "more");
        } catch {
          setOlder("more");
          return "far";
        } finally {
          olderBusy.current = false;
        }
        if (!current()) return "far";
      }
    },
    [id],
  );
  const jump = useCallback(
    async (seq: number) => {
      const mine = ++jumps.current;
      const current = () => mine === jumps.current;
      // The reader is being taken somewhere: the end lets go of them, or the pins that follow the
      // first load would pull them back down to it.
      stick.current = false;
      setUnreached(null);
      const where = await reach(seq, current);
      if (!current()) return;
      if (where !== "here") setUnreached(where);
      setTarget({ seq: where === "here" ? seq : -1, jump: mine });
    },
    [reach],
  );
  useEffect(() => {
    anchored.current = null;
    setTarget(null);
    setUnreached(null);
    return () => {
      jumps.current += 1;
    };
  }, [id]);
  // Only the pane the address is about follows its hash, and only once the session is known to stay
  // on this screen: a plain address that is about to move to orchestration mode leaves the jump to
  // the screen it moves to, which reads the same hash.
  const follows = ownsAddress;
  const anchorReady = follows && !!detail && !orchestrationPath;
  useEffect(() => {
    if (!follows || anchor == null || anchored.current === anchor) return;
    stick.current = false;
    if (!anchorReady) return;
    anchored.current = anchor;
    void jump(anchor);
  }, [follows, anchorReady, anchor, jump]);
  // A hit of the chat's search: the same jump, and the address says where the reader is now.
  const openMessage = useCallback(
    (seq: number) => {
      markAnchor(seq);
      anchored.current = seq;
      void jump(seq);
    },
    [jump],
  );
  // A reply's quote in a sent message leads back to its passage: lit where it is drawn, or, when the
  // windowed list has not drawn that answer, the chat is taken to it first and the passage lit once it is.
  const revealReply = useCallback(
    (reply: SentReply) => {
      if (revealPassage(scroller.current, reply.seq, reply.quote) || reply.seq == null) return;
      const seq = reply.seq;
      openMessage(seq);
      let tries = 0;
      const again = () => {
        if (revealPassage(scroller.current, seq, reply.quote) || ++tries >= 6) return;
        window.setTimeout(again, 350);
      };
      window.setTimeout(again, 450);
    },
    [openMessage],
  );
  // At the message: its turn is rendered, put a little below the top of the screen and lit for a
  // moment. The turns above it take their real heights over the next frames and move it, so it is put
  // back a few times — until the reader takes the list over with a finger or the wheel.
  useEffect(() => {
    const host = scroller.current;
    if (!target || !host) return;
    const index = target.seq < 0 ? -1 : turnFor(turnKeys, target.seq);
    if (index < 0) {
      host.scrollTop = 0;
      return;
    }
    const key = turnKeys[index];
    windowHandle.current?.reveal(key);
    let lit: HTMLElement | null = null;
    let over = false;
    const place = () => {
      if (over || userScrolling.current) return;
      const el = windowHandle.current?.element(key) ?? null;
      if (!el) {
        windowHandle.current?.reveal(key);
        return;
      }
      const moved = el.getBoundingClientRect().top - host.getBoundingClientRect().top - ANCHOR_MARGIN_PX;
      if (Math.abs(moved) >= 1) host.scrollTop += moved;
      // The windowed list may render the turn anew as it moves; the light follows it.
      if (el !== lit) {
        lit?.classList.remove("anchored");
        el.classList.add("anchored");
        lit = el;
      }
    };
    const frame = requestAnimationFrame(place);
    const timers = [60, 180, 400, 800, 1400].map((ms) => window.setTimeout(place, ms));
    const dim = window.setTimeout(() => {
      over = true;
      lit?.classList.remove("anchored");
    }, ANCHOR_LIT_MS);
    return () => {
      cancelAnimationFrame(frame);
      timers.forEach(clearTimeout);
      window.clearTimeout(dim);
      lit?.classList.remove("anchored");
    };
    // The keys are read as they are when the target is set, which is the render the pages went in with.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target]);

  // Follow the newest content only while the reader is at the bottom and not scrolling by hand. A
  // list that grew because the reader opened something in it is not new content: the line they
  // clicked stays where it was, and the end is theirs again only if that leaves them at it. Followed,
  // opening the steps of a turn on the screen at the end threw that turn up and out of view.
  const pinBottom = useCallback(() => {
    const el = scroller.current;
    if (!el) return;
    const line = opened.current;
    if (line && keepOpened(el, line)) {
      const gap = el.scrollHeight - el.scrollTop - el.clientHeight;
      stick.current = gap < 48;
      lastTop.current = el.scrollTop;
      setAtBottom(gap < AT_END_PX);
      return;
    }
    opened.current = null;
    if (stick.current && !userScrolling.current) el.scrollTop = el.scrollHeight;
  }, []);
  useEffect(pinBottom, [turns, pinBottom]);

  // Images, code blocks and the streaming turn take their height after the list has been laid out:
  // while the reader is at the end, the end is where they stay.
  useEffect(() => {
    const el = scroller.current;
    const list = el?.querySelector(".timeline");
    if (!list || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => pinBottom());
    ro.observe(list);
    return () => ro.disconnect();
  }, [pinBottom]);

  // The first paint of a long history lands mid-way once images and code blocks take their height:
  // pin the bottom again after layout settles.
  const firstLoad = useRef(true);
  useEffect(() => {
    if (!detail || !firstLoad.current) return;
    firstLoad.current = false;
    const el = scroller.current;
    if (!el) return;
    const pin = () => {
      if (stick.current) el.scrollTop = el.scrollHeight;
    };
    const raf = requestAnimationFrame(pin);
    const timers = [120, 400, 1000].map((ms) => window.setTimeout(pin, ms));
    return () => {
      cancelAnimationFrame(raf);
      timers.forEach(clearTimeout);
    };
  }, [detail]);

  // A rotation, a split pane opening, a desktop window resized: the list is a different width and
  // every turn a different height. While the reader was at the end, the end is where they stay —
  // the heights are re-measured over the next few frames, so the pin is repeated over them.
  useEffect(() => {
    const vv = window.visualViewport;
    const on = () => {
      const el = scroller.current;
      if (!el || !stick.current) return;
      const pin = () => {
        if (stick.current && scroller.current) scroller.current.scrollTop = scroller.current.scrollHeight;
      };
      const timers = [0, 120, 400].map((ms) => window.setTimeout(pin, ms));
      window.setTimeout(() => timers.forEach(clearTimeout), 600);
    };
    window.addEventListener("orientationchange", on);
    window.addEventListener("resize", on);
    vv?.addEventListener("resize", on);
    return () => {
      window.removeEventListener("orientationchange", on);
      window.removeEventListener("resize", on);
      vv?.removeEventListener("resize", on);
    };
  }, []);

  function jumpToBottom() {
    const el = scroller.current;
    if (!el) return;
    stick.current = true;
    el.scrollTo({ top: el.scrollHeight, behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
    setAtBottom(true);
  }

  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    let timer: number | undefined;
    const startHand = () => {
      userScrolling.current = true;
      window.clearTimeout(timer);
      // The reader scrolling is the reader taking over: a line held after a click would otherwise
      // pull the list back while they go down the result they had just opened in full.
      opened.current = null;
    };
    const endHand = () => {
      timer = window.setTimeout(() => {
        userScrolling.current = false;
      }, 400);
    };
    // A step, the line of a turn's work, a system note: whatever the reader opens or closes is held
    // where it is while the list takes its new height.
    const toggled = (e: Event) => {
      if (e instanceof KeyboardEvent && e.key !== "Enter" && e.key !== " ") return;
      const line = openedLine(e.target, el);
      if (line) opened.current = line;
    };
    // The keyboard and the scrollbar drive the list as a wheel does.
    const keys = (e: KeyboardEvent) => {
      if (SCROLL_KEYS.has(e.key)) {
        startHand();
        endHand();
      }
    };
    // A press right of the content is on the scrollbar; the release may land anywhere on the page.
    const press = (e: PointerEvent) => {
      if (e.target !== el || e.offsetX < el.clientWidth) return;
      startHand();
      window.addEventListener("pointerup", endHand, { once: true });
    };
    el.addEventListener("click", toggled, { capture: true });
    el.addEventListener("keydown", toggled, { capture: true });
    el.addEventListener("keydown", keys);
    el.addEventListener("pointerdown", press, { passive: true });
    el.addEventListener("touchstart", startHand, { passive: true });
    el.addEventListener("touchend", endHand, { passive: true });
    el.addEventListener("wheel", startHand, { passive: true });
    el.addEventListener("wheel", endHand, { passive: true });
    return () => {
      el.removeEventListener("click", toggled, { capture: true });
      el.removeEventListener("keydown", toggled, { capture: true });
      el.removeEventListener("keydown", keys);
      el.removeEventListener("pointerdown", press);
      window.removeEventListener("pointerup", endHand);
      el.removeEventListener("touchstart", startHand);
      el.removeEventListener("touchend", endHand);
      el.removeEventListener("wheel", startHand);
      el.removeEventListener("wheel", endHand);
    };
  }, []);

  function onScroll() {
    const el = scroller.current;
    if (!el) return;
    const gap = el.scrollHeight - el.scrollTop - el.clientHeight;
    stick.current = stillAtEnd({ pinned: stick.current, gap, top: el.scrollTop, lastTop: lastTop.current, hand: userScrolling.current });
    lastTop.current = el.scrollTop;
    // Still pinned with a gap: the history grew under the pin before this event came. Take the end again.
    if (stick.current && gap >= 48) el.scrollTop = el.scrollHeight;
    setAtBottom(stick.current || gap < AT_END_PX);
    // Near the top of what was loaded: ask for the page before it, if the API has one. A history
    // short enough to have arrived whole has no page before it and is never asked for one.
    if (el.scrollTop < 400 && older === "more" && pageable) void loadOlder();
  }

  // A slash command, run by the host. Its answer is a sheet, short or long; a failure is
  // thrown back so the composer can put the line back in the field.
  async function runCommand(line: string) {
    const name = line.slice(1).split(" ")[0].toLowerCase();
    const spec = commands.find((c) => c.name === name);
    if (spec?.confirm && !(await confirmAsync(t("session.command.confirm", { name })))) return;
    // A goal that sets an objective runs the chat on with nobody watching; on a native model that is the
    // riskiest use of the subscription, said once per chat before the first one.
    if (native && name === "goal" && /^\/goal\s+(?!pause\b|resume\b|clear\b)\S/i.test(line.trim()) && !(await unattendedNotice(id, native, "goal"))) return;
    let r: { text: string };
    try {
      r = await api.post<{ text: string }>(`/api/sessions/${id}/command`, { line });
    } catch (e) {
      // A refusal that names its setting (a /compact whose summary model is over its limit) is said
      // in this conversation as well as in the corner, both with the way to the row; the composer,
      // which catches it next, sees it was said and does not say it a third time.
      raiseFromError(e, id);
      throw e;
    }
    // The goal's strip says what `/goal <objective>`, pause, resume and clear did; only a bare `/goal`,
    // which asks to be shown the goal, opens the reply over the chat.
    if (name !== "goal" || !line.trim().slice(5).trim()) setCommandResult({ line, text: r.text });
    load();
  }

  // The message goes out; while a run is on the host holds it until the turn ends, and the queue is
  // re-read so its card — the one that offers to steer instead — is there before the stream says so.
  async function send(text: string, files: File[], running: boolean, clientMessageId?: string, onProgress?: (fraction: number) => void, secrets?: string[], interrupt = false): Promise<"sent" | "queued"> {
    // A message sent while the run is on waits for the end of the turn; one sent past the queue is a
    // steer that breaks off the call under way, so the agent reads it at its very next step.
    const followUp = running && !interrupt;
    const reply = orchestrating ? currentReply(id) : null;
    let result: { receipt?: { status: string }; translating?: TranslatingMessage; command?: boolean };
    const pendingId = clientMessageId ?? crypto.randomUUID();
    const pendingText = text || [...files.map((file) => file.name), ...(secrets ?? []).map((name) => `🔒 ${name}`)].join(", ");
    // Submission can wait behind a busy run for several seconds. Show the operator's words
    // immediately, then let the durable transcript replace this temporary bubble.
    const translating = detail?.translation?.active ? detail.translation.agent : "";
    setSendingMessages((current) => [...current, { id: pendingId, text: pendingText, translating, acked: false }]);
    setSuggestion("");
    stick.current = true;
    // What the artifact open beside the chat shows, read as the message leaves: "this" in the words
    // is the selection there. The chip's drop is spent on this message.
    const artifactContext = takeContext(id);
    try {
      if (files.length > 0) {
        const form = new FormData();
        form.append("text", uploadText(text, reply));
        form.append("client_message_id", pendingId);
        if (artifactContext) form.append("artifact_context", JSON.stringify(artifactContext));
        if (followUp) form.append("follow_up", "true");
        if (interrupt) {
          form.append("steer", "true");
          form.append("interrupt", "true");
        }
        form.append("expected_running", running ? "true" : "false");
        for (const f of files) form.append("files", f, f.name);
        if (secrets?.length) form.append("secrets", secrets.join(","));
        result = await api.upload<typeof result>(`/api/sessions/${id}/upload`, form, onProgress);
      } else {
        result = await api.post<typeof result>(`/api/sessions/${id}/messages`, { ...messageBody(text, { followUp, steer: interrupt, interrupt, clientMessageId: pendingId, reply, secrets }), ...(artifactContext ? { artifact_context: artifactContext } : {}) });
      }
      // A translated session's send is answered as soon as the host has the words, before the translator
      // is: the bubble stays "translating" until the host's change event says where the message went.
      const held = result.translating?.id === pendingId;
      if (!held && result.receipt?.status !== "queued" && result.receipt?.status !== "consumed") throw new Error(t("composer.delivery.unconfirmed"));
      // A line the terminal of a mirrored session ran as its own command is not a message: a bubble held
      // for it would wait for good.
      if (result.command) setSendingMessages((current) => current.filter((m) => m.id !== pendingId));
      else setSendingMessages((current) => current.map((m) => (m.id === pendingId ? { ...m, translating: held ? m.translating || result.translating!.to : "", acked: true } : m)));
    } catch (error) {
      setSendingMessages((current) => current.filter((message) => message.id !== pendingId));
      throw error;
    }
    // Only once the message is out: a send that fails puts the words back and keeps what they answer.
    if (reply) setReply(id, null);
    stick.current = true;
    if (result.receipt?.status === "queued") {
      // The card at once, so the words do not show as a sent bubble for the round trip of the re-read;
      // the re-read, or the change event that may already be on its way, puts the host's list in its place.
      setQueuedInput((q) => withQueued(q, { id: pendingId, kind: followUp ? "follow_up" : "steer", text: pendingText, queued_at: null, files: files.map((file) => file.name) }));
    }
    if (running) void loadQueued();
    load();
    return result.receipt?.status === "queued" ? "queued" : "sent";
  }

  async function answer(answers: Answer[]) {
    try {
      const result = await api.post<{ translating?: TranslatingMessage }>(`/api/sessions/${id}/answer`, { answers });
      // Taken, and with the translator: the card says so at once rather than offer the options again
      // until the session is read.
      const held = result?.translating;
      if (held?.id) setDetail((prev) => (prev ? { ...prev, translating: [...(prev.translating ?? []).filter((m) => m.id !== held.id), held] } : prev));
    } finally {
      // Refused too: a question someone else answered is then drawn as answered rather than left
      // offering options whose send can only be refused again.
      load();
    }
  }

  async function stop() {
    if (!(await confirmDialog({ title: t("session.stop.title"), body: t(focus ? "session.stop.projectBody" : "session.stop.body"), action: t("session.stop.action"), danger: true, cancel: phone ? t("session.stop.keep") : undefined }))) return;
    try {
      await api.post(`/api/sessions/${id}/stop`);
      haptic("medium");
    } catch (e) {
      toast(errorText(e));
    }
  }

  // A turn paused for a remote chat's computer ends the way any run is stopped; the question names the
  // computer, because the run is not working but waiting, and "Stop run" would describe something else.
  async function cancelPaused(device: string) {
    if (!(await confirmDialog({ title: t("remote.cancel.title"), body: t("remote.cancel.body", { device }), action: t("remote.paused.cancel"), danger: true, cancel: t("remote.cancel.keep") }))) return;
    try {
      await api.post(`/api/sessions/${id}/stop`);
    } catch (e) {
      toast(errorText(e));
    }
  }

  async function rename(title: string) {
    setEditingTitle(null);
    if (!title.trim() || title.trim() === detail?.title) return;
    try {
      await api.patch(`/api/sessions/${id}`, { title: title.trim() });
      load();
    } catch (e) {
      toast(errorText(e));
    }
  }

  async function compact() {
    if (busy) {
      toast(t("session.stopfirst"));
      return;
    }
    if (!(await confirmAsync(t("session.compact.title"), { body: t("session.compact.body"), action: t("session.compact.action"), danger: false }))) return;
    try {
      await api.post(`/api/sessions/${id}/compact`, { instructions: "" });
      await load();
    } catch (e) {
      toast(errorText(e));
    }
  }

  async function clearHistory() {
    if (busy) {
      toast(t("session.stopfirst"));
      return;
    }
    if (!(await confirmAsync(t("session.clear.title"), { body: t("session.clear.body"), action: t("session.clear.action") }))) return;
    try {
      await api.post(`/api/sessions/${id}/clear`);
      await load();
    } catch (e) {
      toast(errorText(e));
    }
  }

  // The picker hangs from the control that opened it: the panel's model line opens it under itself, not
  // beside the composer's pill at the far side of the window.
  const openPicker = (anchor?: HTMLElement | null) => composer.current?.openModel(anchor);

  // A visitor's pick is kept beside their link, not on the session. The host's reading of the session
  // already names it for a visitor; the pick is also kept here because the picker narrows the efforts
  // from it before its list of presets has loaded.
  async function chooseModel(body: ModelChoice) {
    try {
      const answer = await api.post<{ share_pick?: VisitPick }>(`/api/sessions/${id}/model`, body);
      if (answer?.share_pick) setVisitPick(answer.share_pick);
      load();
    } catch (e) {
      toast(errorText(e));
    }
  }

  async function chooseMirrorModel(model: string, effort: string) {
    try {
      await api.post(`/api/sessions/${id}/model`, { model, effort });
      load();
    } catch (e) {
      toast(errorText(e));
    }
  }

  async function chooseEffort(effort: string) {
    try {
      const answer = await api.post<{ share_pick?: VisitPick }>(`/api/sessions/${id}/model`, effort === "off" ? { thinking: false } : { thinking: true, reasoning_effort: effort });
      if (answer?.share_pick) setVisitPick(answer.share_pick);
      load();
    } catch (e) {
      toast(errorText(e));
    }
  }

  async function chooseAccount(account: string) {
    try {
      const answer = await api.post<{ share_pick?: VisitPick }>(`/api/sessions/${id}/model`, { account });
      if (answer?.share_pick) setVisitPick(answer.share_pick);
      load();
    } catch (e) {
      toast(errorText(e));
    }
  }

  async function remove() {
    const ends = endsTerminals(sessionTerminals.running.length);
    // Deleting the orchestrator's chat switches the orchestrator off and moves the project to the
    // Agents list, team and board included; taken for removing the project, it once left the
    // operator with a project they had meant to be rid of, so the dialog says which is which.
    const said = orchestrating ? t("session.delete.orchestrator") : t(mirror ? "mirror.delete.body" : "session.delete.body");
    if (!(await confirmAsync(t("session.delete.title"), { body: ends ? `${said} ${ends}` : said, action: t("session.delete.action") }))) return;
    try {
      await api.delete(`/api/sessions/${id}`);
      onBack();
    } catch (e) {
      toast(errorText(e));
    }
  }

  async function detachTelegram() {
    if (!(await confirmAsync(t("session.telegram.detach.title"), { body: t("session.telegram.detach.body"), action: t("session.telegram.detach.action") }))) return;
    try {
      await api.delete(`/api/sessions/${id}/telegram`);
      setDetail((current) => current ? { ...current, telegram_linked: false } : current);
    } catch (e) {
      toast(errorText(e));
    }
  }

  async function exportMarkdown() {
    try {
      const res = await fetch(`/api/sessions/${id}/export/download`, { headers: api.authHeaders() });
      if (!res.ok) throw new Error(String(res.status));
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `session-${id}.md`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (e) {
      toast(t("session.export.failed", { error: String(e) }));
    }
  }

  // A workspace file goes to the panel's Preview tab; a file waiting in the composer, which is
  // nowhere the panel can fetch it from, still opens in the dialog.
  const showInPanel = useCallback(
    (src: PreviewSource) => {
      if ("file" in src) setPreview(src);
      else panel.openFile(src);
    },
    [panel.openFile],
  );

  // What the files tab, a subagent's turn or a job opens: a picture or a clip in the centred viewer
  // while the panel is a column, alone, and everything else in the panel (viewerTarget). Whether the
  // panel covers the chat is read through a ref so the callbacks keep their identity as it changes.
  const panelFullNow = useRef(false);
  panelFullNow.current = !phone && panel.state.expanded && panel.state.tab !== null;
  const openPreview = useCallback(
    (src: PreviewSource) => {
      const media = viewerTarget(src, panelFullNow.current);
      if (!media) return showInPanel(src);
      setGallery({ items: [media], index: 0 });
    },
    [showInPanel],
  );
  // A single click in the Files tab: the file takes the glanced tab's place instead of adding a tab.
  const glanceFile = useCallback(
    (src: PreviewSource) => {
      const media = viewerTarget(src, panelFullNow.current);
      if (media) return setGallery({ items: [media], index: 0 });
      if ("file" in src) setPreview(src);
      else panel.openPreview(src);
    },
    [panel.openPreview],
  );
  // A file renamed, moved or deleted in the Files tab or a folder's view takes its tabs with it.
  const { renameEntries, dropEntries } = panel;
  useEffect(() => watchChanges((change) => {
    for (const [from, to] of change.moved) renameEntries(change.base, from, to);
    if (change.removed.length) dropEntries(change.base, change.removed);
  }), [renameEntries, dropEntries]);

  // What the conversation opens: the same, with the conversation's other media a swipe away. The
  // turns are read through a ref so the context, and with it every drawn turn, does not change with
  // each new step.
  const turnsNow = useRef<Turn[]>([]);
  turnsNow.current = turns;
  const placesNow = useRef({ workspace: "", folders: NO_FOLDERS });
  placesNow.current = { workspace: detail?.workspace ?? "", folders: paneFolders };
  const openFromChat = useCallback(
    (src: PreviewSource) => {
      const media = viewerTarget(src, panelFullNow.current);
      if (!media) return showInPanel(src);
      const { workspace, folders } = placesNow.current;
      setGallery(galleryFor(conversationMedia(turnsNow.current, id, workspace, folders), media));
    },
    [id, showInPanel],
  );

  // Ctrl/⌘ . toggles the panel, with Shift it covers the chat. The pane the URL names owns the keys.
  useEffect(() => {
    if (phone || !ownsAddress) return;
    const onKey = (e: KeyboardEvent) => {
      // Ctrl+. belongs to the program in a focused terminal.
      if (insideTerminal(e.target)) return;
      const which = panelShortcut(e);
      if (!which) return;
      e.preventDefault();
      if (which === "toggle") panel.toggle();
      else panel.expand();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [phone, ownsAddress, panel.toggle, panel.expand]);

  const terminalDock = useTerminalDock(id, sessionTerminals, { preferredEnv: detail?.project?.settings?.default_env, phone, toast });
  const openTerminalFile = useCallback((path: string, line?: number) => openPreview({ base: sessionBase(id), path, lines: line ? String(line) : undefined }), [id, openPreview]);
  const toggleDock = terminalDock.toggle;

  // Ctrl+` opens and closes the terminal dock, from anywhere in the session — the terminal included,
  // where it is the one key the program does not get. Ctrl+J (⌘J on a Mac) does the same outside a
  // terminal, as in VS Code. Matched by the physical key, so both work in a Russian layout too.
  useEffect(() => {
    if (phone || !ownsAddress) return;
    const mac = isMac();
    const onKey = (e: KeyboardEvent) => {
      if (!dockShortcut(e, mac)) return;
      if (e.code === "KeyJ" && insideTerminal(e.target)) return;
      e.preventDefault();
      toggleDock();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [phone, ownsAddress, toggleDock]);

  // Ctrl+Shift+` asks where to open a new terminal, from anywhere in the session; Ctrl+Shift+W ends
  // the terminal in front (the dock's active tab, or the maximised one) as its ✕ does — only while
  // the focus is in the terminals, so the key never ends a terminal the operator is not looking at.
  const { ask: askTerminal, close: closeTerminal } = terminalDock;
  const frontTerminal = terminalDock.full ?? terminalDock.state.active;
  useEffect(() => {
    if (phone || !ownsAddress) return;
    const onKey = (e: KeyboardEvent) => {
      const command = terminalCommandKey(e);
      if (command === "new") {
        e.preventDefault();
        askTerminal();
      } else if (command === "close" && frontTerminal && (e.target as HTMLElement | null)?.closest?.(".term-dock, .term-full")) {
        e.preventDefault();
        void closeTerminal(frontTerminal);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [phone, ownsAddress, askTerminal, closeTerminal, frontTerminal]);

  // Where this chat lives, for a link to one of its messages. The orchestrator's chat and a project's
  // sessions are opened in orchestration mode; a link to their plain address took a detour through
  // the Agents screen and a redirect before it arrived.
  const link = focus
    ? orchestrating ? projectHome(focus.projectId) : projectSessionPath(focus.projectId, id)
    : main ? pathFor("orchestration") : (detail && orchestrationPathOf(detail, mainSession)) || pathFor("agents", id);
  const sessionCtx = useMemo(
    () => ({
      id,
      workspace: detail?.workspace ?? "",
      folders: paneFolders,
      preview: openFromChat,
      openJobs: () => panel.open("jobs"),
      openBrowser,
      openSources,
      toast,
      link,
      asking: questionsKey(detail?.pending?.questions ?? null),
      compose: (text: string) => {
        if (!composer.current) return false;
        composer.current.insert(text);
        return true;
      },
      reveal: revealReply,
      // A translation is a call to a model of the host's, which spends nothing on a session that is not its own.
      translateInto: mirror ? undefined : detail?.translation?.operator,
      native,
    }),
    [id, detail?.workspace, paneFolders, openFromChat, panel.open, openBrowser, openSources, toast, link, detail?.pending?.questions, revealReply, detail?.translation?.operator, native],
  );
  const shownSources = useMemo(() => {
    if (panel.state.tab !== "sources") return null;
    const chosen = sourcesOf ? turns.find((turn) => turn.key === sourcesOf) : undefined;
    const turn = chosen ?? [...turns].reverse().find((each) => each.answer && sourceCount(turnSources(each.answer, each.activity)) > 0);
    return turn ? turnSources(turn.answer, turn.activity) : null;
  }, [panel.state.tab, sourcesOf, turns]);

  // What the answer cited, clicked: a file opens at the lines it named, a Verify receipt opens as a
  // receipt, and any other run id is a background job — it opens in the Jobs tab,
  // following its output (a job the host no longer knows says so there and offers its log as a file).
  useEffect(() => {
    const workspace = detail?.workspace ?? "";
    const on = (e: Event) => {
      const cited = (e as CustomEvent<EvidenceRequest>).detail;
      if (!cited) return;
      // Every pane of the split view hears the chip; the pane it was pressed in answers it, and a chip
      // in no pane (one in the side panel) is the focused pane's.
      if (splitRole.current) {
        const from = e.target instanceof Element ? e.target : null;
        const mine = !!from && !!chatBox.current?.contains(from);
        if (!mine && (guestNow.current || !!from?.closest(".split-cell"))) return;
      }
      if (cited.kind === "run") {
        if (/^v\d+$/.test(cited.id)) setReceipt(cited.id);
        else { setJobOpen(cited.id); panel.open("jobs"); }
        return;
      }
      const rel = workspaceRelative(cited.path, workspace);
      if (rel) openFromChat({ base: sessionBase(id), path: rel, lines: cited.lines });
      else toast(t("session.outside", { path: cited.path }));
    };
    document.addEventListener(EVIDENCE_EVENT, on);
    return () => document.removeEventListener(EVIDENCE_EVENT, on);
  }, [id, detail?.workspace, toast, openPreview, openFromChat, panel.open]);
  // A snapshot from the panel, for this conversation's composer: the picture as an attachment and its
  // address as a line of the draft. The field is not focused on a phone, where the sheet covers it.
  useEffect(() => {
    const on = (e: Event) => {
      const asked = (e as CustomEvent<ComposeRequest>).detail;
      if (!asked || asked.taken || asked.sessionId !== id || !composer.current) return;
      asked.taken = true;
      composer.current.addFiles(asked.files);
      if (asked.text) composer.current.insert(asked.text, !phone);
    };
    window.addEventListener(COMPOSE_EVENT, on);
    return () => window.removeEventListener(COMPOSE_EVENT, on);
  }, [id, phone]);
  const staffId = focus && detail?.staff ? detail.staff.id : null;
  const hasDetails = panelTabs.includes("details");
  const focusPlaceholder = placeholder ?? (orchestrating ? t("focus.composer") : staffName ? t("focus.composer.staff", { name: staffName }) : undefined);

  // What Retry regenerates after a failed run: the assistant message the run left after the last
  // operator turn, if it left one; a run that failed before answering has nothing to regenerate.
  const retrySeq = (() => {
    for (const message of [...(detail?.messages ?? [])].reverse()) {
      if (message.role === "user") return null;
      if (message.role === "assistant" && typeof message.seq === "number") return message.seq;
    }
    return null;
  })();
  // The phone's tile shows how many notes the chat has; a desktop has the tab itself for that.
  const notesListing = useQuery<NotesListing>(id && !pane && !bare && !embedded ? notesKey(id) : null, { staleMs: 30000 }).data;
  const notesCount = (notesListing?.chat?.notes?.length ?? 0) + (detail?.project && isProject(detail.project) ? notesListing?.project_scope?.notes?.length ?? 0 : 0);
  const lastSeq = detail?.messages.reduce<number | null>((last, message) => (typeof message.seq === "number" ? message.seq : last), null) ?? null;
  // The phone's bar and its ⋮ sheet hold the same commands as the desktop header above; a command
  // added there belongs in one of these two lists too, or a phone loses it.
  // The workspace in the operator's own file manager, where there is one in front of them.
  const revealer = useReveal();
  const revealWorkspace = () => void revealer?.reveal({ session_id: id });
  // A link set to no terminals: the visitor has no way in to them, and the host lists none anyway.
  const noTerminals = !!mirror || (visit && visitLimits()?.terminals === "none");
  const phoneTiles: SessionTile[] = phone && !pane ? [
    { id: "search", icon: "search", label: t("session.phone.search"), onSelect: () => setPhoneSheet("search") },
    ...(noTerminals ? [] : [{ id: "terminal", icon: "terminal", label: t("session.phone.terminal"), count: sessionTerminals.running.length, disabled: !!terminalDock.reason && sessionTerminals.running.length === 0, onSelect: () => terminalDock.setSheet(true) } as SessionTile]),
    ...(computer.view !== "hidden" && !visit ? [{ id: "computer", icon: "monitor" as IconName, label: t("cu.button"), attn: computer.view === "mine" || computer.view === "paused", onSelect: () => setComputerOpen(true) }] : []),
    ...(hasBrowser ? [{ id: "browser", icon: "globe" as IconName, label: t("panel.tab.browser"), attn: !!browserShown?.needs_you, onSelect: openBrowser }] : []),
    ...(waitingRequests.length ? [{ id: "approvals", icon: "shield" as IconName, label: t("panel.tab.approvals"), count: waitingRequests.length, attn: true, onSelect: () => panel.open("approvals") }] : []),
    ...(questionsShown ? [{ id: "questions", icon: "ask" as IconName, label: t("panel.tab.questions"), count: waiting, attn: waiting > 0, onSelect: () => panel.open("questions") }] : []),
    ...(panelTabs.includes("files") && hasDetails ? [{ id: "files", icon: "folder" as IconName, label: t("panel.tab.files"), onSelect: () => panel.open("files") }] : []),
    ...(hasDetails ? [{ id: "details", icon: "settings" as IconName, label: t("panel.tab.details"), onSelect: () => { setDetailsFocus("session"); panel.open("details"); } }] : []),
    ...(panelTabs.includes("preview") && panel.state.stack.length > 0 ? [{ id: "preview", icon: "eye" as IconName, label: t("panel.tab.preview"), onSelect: () => panel.open("preview") }] : []),
    ...(panelTabs.includes("jobs") && hasDetails ? [{ id: "jobs", icon: "activity" as IconName, label: t("panel.tab.jobs"), onSelect: () => panel.open("jobs") }] : []),
    ...(panelTabs.includes("notes") ? [{ id: "notes", icon: "note" as IconName, label: t("panel.tab.notes"), count: notesCount || undefined, onSelect: () => panel.open("notes") }] : []),
    ...(boardOffered ? [{ id: "board", icon: "board" as IconName, label: t("panel.tab.board"), count: boardFigures.open || undefined, onSelect: () => panel.open("board") }] : []),
    ...(panelTabs.includes("subagents") ? [{ id: "subagents", icon: "spawn" as IconName, label: t("panel.tab.subagents"), count: detail?.subagents?.length || undefined, onSelect: () => panel.openSubagent(null) }] : []),
    ...(panelTabs.includes("agents") ? [{ id: "agents", icon: "bots" as IconName, label: t("panel.tab.agents"), count: talksWaiting || undefined, attn: guestHeld.length > 0 || agentTalks.some((talk) => talk.held > 0), onSelect: openAgents }] : []),
    ...(hasDetails ? [{ id: "mcp", icon: "plug" as IconName, label: t("session.mcp"), onSelect: () => { setDetailsFocus("mcp"); panel.open("details"); } }] : []),
    ...(sessionArtifacts?.length ? [{ id: "artifacts", icon: "shapes" as IconName, label: t("panel.tab.artifacts"), count: sessionArtifacts.length, onSelect: () => panel.openArtifact(null) }] : []),
  ] : [];
  const contextPct = detail?.context?.window ? Math.round((100 * detail.context.tokens) / detail.context.window) : null;
  // A chat that is still alone in a project of its own can become a project from its own menu too.
  const makeProject = makeProjectCommand(detail?.project, () => setPromoting(true));
  // A link is made from an ordinary chat: not the main chat, a project's orchestrator or a helper's own.
  const guestable = !!detail && !main && !orchestrating && !visit && !detail.subagent_of;
  // The folder the chat works in, and whether it can be carried between the host and the container.
  const sessionFolder = detail?.project?.folders?.find((folder) => folder.id === detail.folder_id) ?? detail?.project?.folders?.[0] ?? null;
  const environments = useQuery<ProjectEnvironments>(sessionFolder && !focus && !main && !orchestrating && !visit ? "/api/project-environments" : null, { staleMs: 60000 }).data;
  const folderMovable = !!sessionFolder && !focus && !main && !orchestrating && !visit && movable(sessionFolder, environments);
  const copySessionId = async () => {
    const ok = await copyText(id);
    if (!ok) toast(id);
    return ok;
  };
  // The session's menu, the chat header's ⋯. The rare things the Details tab used to carry as buttons in
  // its cards — change the model, move the folder, copy the id, clear, delete — are here.
  const away = !!mirror && mirror.state !== "online";
  const sessionMenu: MenuItem[] = mirror ? [
    { label: t("session.rename"), icon: "pen", disabled: away, onSelect: () => setEditingTitle(detail?.title ?? "") },
    { label: t("session.model.menu"), icon: "model", disabled: away, onSelect: () => openPicker() },
    { label: t("panel.tab.notes"), icon: "note", onSelect: () => panel.open("notes") },
    ...(onSplit ? [{ label: t("session.split"), icon: "split" as IconName, onSelect: onSplit }] : []),
    ...(inGrid ? [{ label: t("split.alone"), icon: "expand" as IconName, onSelect: () => openAlone(id) }] : []),
    "-",
    { label: t("session.export"), icon: "download", onSelect: exportMarkdown },
    { label: t("session.copyid"), icon: "copy", ticks: true, onSelect: copySessionId },
    { label: t("session.compact"), icon: "compact", onSelect: compact, disabled: busy || away },
    "-",
    { label: t("session.delete"), icon: "trash", onSelect: remove, danger: true },
  ] : visit ? [
    ...(hasDetails ? [{ label: t("session.model.menu"), icon: "model" as IconName, onSelect: () => openPicker() }] : []),
    ...(hasDetails
      ? [
          "-" as const,
          { label: t("panel.tab.details"), icon: "settings" as IconName, onSelect: () => { setDetailsFocus("session"); panel.open("details"); } },
          ...(panelTabs.includes("files") ? [{ label: t("session.files"), icon: "folder" as IconName, onSelect: () => panel.open("files") }] : []),
          ...(panelTabs.includes("jobs") ? [{ label: t("panel.tab.jobs"), icon: "activity" as IconName, onSelect: () => panel.open("jobs") }] : []),
          ...(panelTabs.includes("notes") ? [{ label: t("panel.tab.notes"), icon: "note" as IconName, onSelect: () => panel.open("notes") }] : []),
        ]
      : []),
    "-",
    { label: t("session.copyid"), icon: "copy", ticks: true, onSelect: copySessionId },
    { label: t("session.compact"), icon: "compact", onSelect: compact, disabled: busy },
  ] : [
    { label: t("session.rename"), icon: "pen", onSelect: () => setEditingTitle(detail?.title ?? "") },
    ...(hasDetails && !orchestrating ? [{ label: t("session.model.menu"), icon: "model" as IconName, onSelect: () => openPicker() }] : []),
    // A session in a project's focus mode stays in its project; the orchestrator's chat has no
    // files or jobs of its own to show.
    ...(focus ? [] : [{ label: t("session.project.move"), icon: "folder" as IconName, onSelect: () => setMoving(true) }]),
    ...(folderMovable ? [{ label: t(sessionFolder!.env === "container" ? "move.tohost" : "move.tocontainer"), icon: "forward" as IconName, onSelect: () => setMovingFolder(true) }] : []),
    ...(!focus && makeProject ? [makeProject] : []),
    "-",
    ...(hasDetails
      ? [
          { label: t("panel.tab.details"), icon: "settings" as IconName, onSelect: () => { setDetailsFocus("session"); panel.open("details"); } },
          ...(panelTabs.includes("files") ? [{ label: t("session.files"), icon: "folder" as IconName, onSelect: () => panel.open("files") }] : []),
          ...(revealer ? [{ label: revealer.label, icon: "external" as IconName, onSelect: revealWorkspace }] : []),
          ...(panelTabs.includes("jobs") ? [{ label: t("panel.tab.jobs"), icon: "activity" as IconName, onSelect: () => panel.open("jobs") }] : []),
          ...(panelTabs.includes("notes") ? [{ label: t("panel.tab.notes"), icon: "note" as IconName, onSelect: () => panel.open("notes") }] : []),
          { label: t("session.mcp"), icon: "plug" as IconName, onSelect: () => { setDetailsFocus("mcp"); panel.open("details"); } },
        ]
      : []),
    ...(onSplit ? [{ label: t("session.split"), icon: "split" as IconName, onSelect: onSplit }] : []),
    ...(inGrid ? [{ label: t("split.alone"), icon: "expand" as IconName, onSelect: () => openAlone(id) }] : []),
    // This chat's schedules over the chat; the dialog's switch reaches everyone else's.
    ...(id ? [{ label: t("session.schedules"), icon: "calendar" as IconName, onSelect: () => openSchedules({ sessionId: id, selected: null }) }] : []),
    "-",
    { label: t("session.share"), icon: "share", onSelect: () => setSharing(true) },
    ...(guestable ? [{ label: t("session.guest"), icon: "link" as IconName, onSelect: () => setGuesting(true) }] : []),
    ...(agentTalks.length ? [{ label: t("session.talks"), icon: "bots" as IconName, onSelect: openAgents }] : []),
    { label: t("session.export"), icon: "download", onSelect: exportMarkdown },
    { label: t("session.copyid"), icon: "copy", ticks: true, onSelect: copySessionId },
    { label: t("session.compact"), icon: "compact", onSelect: compact, disabled: busy },
    ...(detail?.telegram_linked ? [{ label: t("session.telegram.detach"), icon: "unlink" as IconName, onSelect: detachTelegram }] : []),
    "-",
    { label: t("session.clear"), icon: "trash", onSelect: clearHistory, disabled: busy, danger: true },
    { label: t("session.delete"), icon: "trash", onSelect: remove, danger: true },
  ];
  // A visitor's menus keep what stays inside the session; the host refuses the rest whatever is pressed.
  const phoneRows: SessionRow[] = phone && !pane && mirror ? [
    { icon: "pen", label: t("session.rename"), disabled: away, onSelect: () => setPhoneSheet("rename") },
    { icon: "download", label: t("session.export"), onSelect: exportMarkdown },
    { icon: "copy", label: t("session.copyid"), onSelect: () => void copySessionId() },
    { icon: "compact", label: t("session.compact"), value: contextPct !== null ? `${contextPct} %` : undefined, disabled: busy || away, onSelect: compact },
    { icon: "trash", label: t("session.delete"), danger: true, onSelect: remove },
  ] : phone && !pane && visit ? [
    { icon: "copy", label: t("session.copyid"), onSelect: () => void copySessionId() },
    { icon: "compact", label: t("session.compact"), value: contextPct !== null ? `${contextPct} %` : undefined, disabled: busy, onSelect: compact },
  ] : phone && !pane ? [
    { icon: "pen", label: t("session.rename"), onSelect: () => setPhoneSheet("rename") },
    ...(focus ? [] : [{ icon: "folder" as IconName, label: t("session.project.move"), value: detail?.project?.name, onSelect: () => setMoving(true) }]),
    ...(folderMovable ? [{ icon: "forward" as IconName, label: t(sessionFolder!.env === "container" ? "move.tohost" : "move.tocontainer"), onSelect: () => setMovingFolder(true) }] : []),
    ...(!focus && makeProject ? [{ icon: makeProject.icon!, label: makeProject.label, onSelect: makeProject.onSelect }] : []),
    // A helper's own chat leads back to its leader; a leader's helpers are a tile of the panel above.
    ...(detail?.subagent_of ? [{ icon: "back" as IconName, label: t("session.leader.word"), value: detail.leader_title ?? undefined, onSelect: () => onOpen?.(detail.subagent_of!) }] : []),
    ...(lastSeq !== null && !main && !orchestrating ? [{ icon: "fork" as IconName, label: t("session.phone.fork"), onSelect: () => void turnAction("fork", lastSeq) }] : []),
    ...(onSplit ? [{ icon: "split" as IconName, label: t("session.split"), onSelect: onSplit }] : []),
    { icon: "share", label: t("session.share"), value: detail?.share && detail.share.mode !== "local" ? t(detail.share.mode === "public" ? "session.share.chip.public" : "session.share.chip.key") : undefined, onSelect: () => setSharing(true) },
    ...(guestable ? [{ icon: "link" as IconName, label: t("session.guest"), onSelect: () => setGuesting(true) }] : []),
    { icon: "download", label: t("session.export"), onSelect: exportMarkdown },
    { icon: "copy", label: t("session.copyid"), onSelect: () => void copySessionId() },
    ...(revealer && hasDetails ? [{ icon: "external" as IconName, label: revealer.label, onSelect: revealWorkspace }] : []),
    { icon: "compact", label: t("session.compact"), value: contextPct !== null ? `${contextPct} %` : undefined, disabled: busy, onSelect: compact },
    ...(detail?.telegram_linked ? [{ icon: "unlink" as IconName, label: t("session.telegram.detach"), onSelect: detachTelegram }] : []),
    { icon: "trash", label: t("session.clear"), danger: true, disabled: busy, onSelect: clearHistory },
    { icon: "trash", label: t("session.delete"), danger: true, onSelect: remove },
  ] : [];
  // An idle session with jobs still running has not finished: say what it waits for rather than look done.
  const idleWaiting = !busy && !saving && !compacting && status !== "failed";
  const jobsPending = idleWaiting ? detail?.background_count ?? 0 : 0;
  const waitingLine = idleWaiting ? waitingWords(jobsPending, detail?.subagents_running ?? 0) : "";
  // The folder the chat works in, while it is being carried between the container and the host.
  const folderMove = useFolderMove(detail?.folder_id ?? detail?.project?.folders?.[0]?.id);
  // On a live link's page the host's reading already names the visitor's own pick, model and effort both.
  const effortText = detail ? effortWord(detail.reasoning_effort, detail.thinking !== false) : "";
  // The panel's Overview: the chat's state in one line, what it runs on, and a row a tool with what is
  // behind it; the "+" menu says the same figures beside the tools that are not open.
  const changedFiles = chatChanges.data?.repository ? chatChanges.data.files : [];
  const overviewStatus: OverviewStatus = compacting ? { tone: "live", word: t("status.compacting") }
    : status === "running" ? { tone: "live", word: t("status.running"), since: detail?.run_started_at }
    : status === "waiting" || (questionsShown && waiting > 0) ? { tone: "attn", word: t("status.waiting"), since: status === "waiting" ? detail?.run_started_at : null }
    : status === "failed" ? { tone: "bad", word: t("status.failed") }
    : canResearch && researchStatus ? { tone: researchStatus === "running" ? "live" : researchStatus === "partial" ? "attn" : "idle",
        word: t("research.title") + " · " + t(`research.${researchStatus}`) }
    : { tone: "idle", word: waitingLine || t(detail?.messages.length ? "panel.ov.idle" : "panel.ov.fresh") };
  const overviewMeta = detail ? <>
    {orchestrating ? <span>{shortModel(detail.fallback?.to ?? detail.model, 32)}</span>
      : <button type="button" className="ov-model" onClick={(e) => openPicker(e.currentTarget)} aria-haspopup="menu" title={t("strip.model.title", { model: detail.fallback?.to ?? detail.model })}>{shortModel(detail.fallback?.to ?? detail.model, 32)}</button>}
    {effortText && <span>{effortText}</span>}
    {!mirror && <span className={detail.bypass ? "attn" : undefined}>{t(detail.bypass ? "panel.ov.bypass" : "panel.ov.asks")}</span>}
    {detail.branch && <span>{t("panel.ov.branch", { branch: detail.branch })}</span>}
  </> : null;
  const runningHelpers = detail?.subagents?.filter((child) => child.running) ?? [];
  const boardTag = `${boardFigures.done}/${boardFigures.all}`;
  // What the chat's model costs, on the front page: the subscription it runs on as a block of its
  // windows (what "$0 · today unmetered" said nothing about), else the metered spend as a row. A
  // subscription the host has no windows for draws nothing rather than zeros, unless it is signed out
  // or reports an error, which the reader has to hear; a reading left from another chat's provider is ignored.
  const usageKnown = !!provider && providerUsage?.provider === provider;
  const subscription = usageKnown ? providerUsage!.subscription : undefined;
  const quotaWindows = subscription?.windows ?? [];
  const usageNote = subscription && !subscription.logged_in ? t("usage.notloggedin") : subscription?.error || "";
  const overviewUsage: OverviewUsage | null = detail && subscription && (quotaWindows.length > 0 || subscription.limit_reached || usageNote)
    ? { provider, name: providerLabel(provider), plan: planName(subscription.plan), account: detail.account || undefined, windows: quotaWindows, limit: !!subscription.limit_reached, note: usageNote || undefined }
    : null;
  const today = detail ? spendToday(detail.usage) : null;
  const usageRow: OverviewRow | null = !detail || overviewUsage || (!usageKnown && !((detail.usage.usd ?? 0) > 0)) ? null
    : subscription && !((detail.usage.usd ?? 0) > 0) ? null
    : { tab: "usage", kind: "spend", name: t("panel.tab.usage"), text: detail.usage.usd_today != null && detail.usage.usd_today > 0 ? `${fmtUsd(detail.usage.usd)} ${today!.short}` : fmtUsd(detail.usage.usd) };
  // What the Overview's block of differences is built from: what Details shows, plus what waits in the
  // composer. Its rows open the place their Details line opens.
  const overviewFacts = detail ? { detail, conductor: orchestrating || main, schedules, approvals: waitingRequests.length, queued: queuedInput.length, moving: !!folderMove } : undefined;
  const openDifference = (target: DifferenceTarget) => {
    if (!target) return;
    if ("details" in target) {
      setDetailsFocus(target.details);
      panel.open("details");
      return;
    }
    if ("tab" in target) {
      panel.open(target.tab);
      return;
    }
    document.querySelector<HTMLElement>(".composer .steer button")?.focus();
  };
  const overviewRows: OverviewRow[] = !detail ? [] : [
    ...(questionsShown && waiting > 0 ? [{ tab: "questions" as PanelTab, name: t("panel.tab.questions"), text: plural("questions.line", waiting), tag: String(waiting), tone: "attn" as const }] : []),
    ...(changedFiles.length ? [{ tab: "changes" as PanelTab, name: t("panel.tab.changes"), text: changesSummary(changedFiles), tag: `+${chatChanges.data!.added} −${chatChanges.data!.removed}`, tone: "add" as const }] : []),
    ...(boardOffered && boardFigures.all > 0 ? [{ tab: "board" as PanelTab, name: t("panel.tab.board"), text: boardNow(chatBoard.tasks), tag: boardTag }] : []),
    ...(researchRun && panelTabs.includes("research") ? [{ tab: "research" as PanelTab, name: t("research.title"), text: researchPhase(researchRun), tag: String(researchRun.source_count) + " " + t("research.sources") }] : []),
    ...(panelTabs.includes("subagents") && detail.subagents?.length ? [{ tab: "subagents" as PanelTab, name: t("panel.tab.subagents"), text: (runningHelpers[0] ?? detail.subagents[0]).name ?? plural("panel.ov.helpers", detail.subagents.length), tag: runningHelpers.length ? t("panel.ov.running", { n: runningHelpers.length }) : String(detail.subagents.length), tone: runningHelpers.length ? "live" as const : undefined }] : []),
    ...(panelTabs.includes("browser") && browserShown ? [{ tab: "browser" as PanelTab, name: t("panel.tab.browser"), text: t(browserShown.needs_you ? "panel.ov.browser.you" : browserShown.acting ? "panel.ov.browser.acting" : "panel.ov.browser.idle"), tone: browserShown.needs_you ? "attn" as const : undefined }] : []),
    ...(panel.state.stack.length > 0 ? [{ tab: "preview" as PanelTab, name: t("panel.tab.preview"), text: panel.state.stack[panel.state.at]?.path ?? "" }] : []),
    ...(panelTabs.includes("files") ? [{ tab: "files" as PanelTab, name: t("panel.tab.files"), text: detail.workspace_name || detail.project?.name || detail.workspace }] : []),
    ...(panelTabs.includes("notes") ? [{ tab: "notes" as PanelTab, name: t("panel.tab.notes"), text: notesCount ? plural("panel.ov.notes", notesCount) : t("panel.ov.notes.none"), tag: notesCount ? String(notesCount) : undefined }] : []),
    ...(sessionArtifacts?.length ? [{ tab: "artifacts" as PanelTab, name: t("panel.tab.artifacts"), text: sessionArtifacts[0].title || t("artifacts.untitled"), tag: String(sessionArtifacts.length) }] : []),
    ...(detail.context ? [{ tab: "context" as PanelTab, name: t("panel.tab.context"), text: detail.context.window > 0 ? t("strip.context.of", { used: fmtTok(detail.context.tokens), window: fmtTok(detail.context.window) }) : fmtTok(detail.context.tokens), tag: contextPct !== null ? `${contextPct}%` : undefined, tone: contextPct !== null && contextPct >= 80 ? "attn" as const : undefined }] : []),
    ...(usageRow ? [usageRow] : []),
  ].filter((row) => panelTabs.includes(row.tab));
  const panelFigures: Partial<Record<PanelTab, string>> = {
    ...(changedFiles.length ? { changes: String(changedFiles.length) } : {}),
    ...(detail?.subagents?.length ? { subagents: String(runningHelpers.length || detail.subagents.length) } : {}),
    ...(contextPct !== null ? { context: `${contextPct}%` } : {}),
    ...(boardOffered && boardFigures.all > 0 ? { board: boardTag } : {}),
    ...(notesCount ? { notes: String(notesCount) } : {}),
    ...(sessionArtifacts?.length ? { artifacts: String(sessionArtifacts.length) } : {}),
    ...(questionsShown && waiting ? { questions: String(waiting) } : {}),
  };
  // A remote chat names its computer and folder, and says when the computer is not there; a turn held
  // for it is a pause, not work, so the live bar steps aside for the banner that says what to do.
  const remote = remoteOf(detail);
  const remoteNow = useRemoteState(remote);
  const remotePaused = remoteNow === "paused";
  const phoneSub = offline ? <StateSub tone="offline">{t("session.phone.reconnecting")}</StateSub>
    : mirror && mirror.state !== "online" ? <StateSub tone="offline">{t(`mirror.state.${mirror.state}`)}</StateSub>
    : remote && !mirror && remoteNow && remoteNow !== "connected" ? <StateSub tone={remotePaused ? "waiting" : "offline"}>{t(`remote.state.${remoteNow}`)}</StateSub>
    : compacting ? <StateSub tone="compacting">{t("session.compacting.bar")}</StateSub>
    : busy ? <LiveSub status={status} base={tail} live={live} />
    : saving ? <StateSub tone="saving">{t("session.livebar.saving")}</StateSub>
    : status === "failed" ? <StateSub tone="failed">{statusWord("failed")}</StateSub>
    : waitingLine ? <StateSub tone="running">{waitingLine}</StateSub>
    : ahead ? <span>{t("session.compacting.ahead", { what: compactionStage(ahead) })}</span>
    : remote ? <span className="ph-chat-remote">{remotePlace(remote)}</span>
    : detail?.fallback ? <span className="ph-chat-fallback">{shortModel(detail.fallback.to, 28)}</span>
    : null;
  // Over the title: the chat it helps, or the project it lives in, as the desktop's header leads with,
  // and like it not when the project's name is the chat's own.
  const phoneOver = detail?.subagent_of ? (detail.leader_title ?? t("session.leader.word"))
    : detail && isProject(detail.project) && detail.project.name !== detail.title ? detail.project.name
    : undefined;
  const phoneChip = phone && browserShown
    ? <BrowserHeadButton groups={browsers.groups} onOpen={openBrowser} streaming={panel.state.tab !== "browser"} saving={deviceSaving(true)} />
    : phone && questionScope && waiting > 0
      ? <IconButton icon="ask" label={plural("questions.line", waiting)} badge={waiting} className="ph-ib questions-headbtn attn" onClick={() => panel.open("questions")} />
      : null;
  return (
    <FocusChatContext.Provider value={focusChat}>
    <ComposeTarget.Provider value={id}>
    <PaneKeys.Provider value={outerKeys && !guest}>
    <div ref={chatBox} className={`chat ${pane ? "pane" : ""} ${focus ? `in-project ${focus.kind}` : ""} ${panel.state.tab && !phone && !split ? "with-panel" : ""} ${panel.state.expanded && !phone && !split ? "panel-full" : ""}`} style={panelPx && !split ? { ["--panel-w" as string]: `${panelPx}px` } : undefined}>
      {bare || headless ? null : phone && !pane ? <>
        <SessionTopBar
          title={detail?.title ?? "…"}
          over={phoneOver}
          // The phone's bar has no room beside the title: the BYPASS mark rides at the head of the line
          // under it, so a session that asks nobody is told apart on a phone too.
          sub={detail?.bypass || native ? <>{detail?.bypass && <BypassMark on />}{native && <NativeMark vendor={native} />} {phoneSub}</> : phoneSub}
          back={main || focus?.kind === "member" ? onBack : undefined}
          onTitle={hasDetails ? () => { setDetailsFocus("session"); panel.open("details"); } : undefined}
          chip={phoneChip ?? headActions ?? undefined}
          onPanel={visit ? undefined : () => panel.open(panel.state.tab ?? "details")}
          onMenu={() => setPhoneSheet("menu")}
          shared={!visit && detail?.share && detail.share.mode !== "local" ? (detail.share.mode === "public" ? "public" : "key") : null}
          secret={isPrivate(detail)}
          bare={visit}
        />
        {offline && <Banner strip tone="warn" icon="reload" className="ph-chat-strip">{t("session.phone.reconnecting")}</Banner>}
        {remote && <RemotePaused b={remote} onCancel={() => cancelPaused(remote.device_name)} />}
      </> : <div className={`chat-head ${busy || saving || compacting ? "live" : ""}`}>
        {aside && (
          <button className="iconbtn" onClick={onBack} aria-label={t("session.closepane")} title={t("session.closepane")}>
            <Icon name="close" />
          </button>
        )}
        {/* One line, as every page's header: where the chat lives, then its title, then what the run is
            doing in the meta size. The model and its thinking left the header for the composer, which
            names them beside the field they apply to; two lines in 52 px read as a second toolbar.
            In the split view the title is the pane's handle: dragged, it moves the pane to another
            place of the grid, as a window is moved by its title bar. */}
        <div className="grow chat-identity" draggable={inGrid} onDragStart={inGrid ? (e) => startPaneDrag(e, { id, title: detail?.title ?? "" }) : undefined}>
          {/* The crumb and its arrow give way together, so a crumb cut to nothing leaves no lone arrow. */}
          {detail?.subagent_of ? (
            <span className="chat-crumbs">
              <button className="leader-link chat-crumb" onClick={() => onOpen?.(detail.subagent_of!)} title={t("session.leader")}>
                <span className="truncate">{detail.leader_title ?? t("session.leader.word")}</span>
              </button>
              <span className="chat-crumb-sep" aria-hidden><Icon name="forward" size={14} /></span>
            </span>
          ) : detail && isProject(detail.project) && detail.project.name !== detail.title ? (
            <span className="chat-crumbs">
              <span className="chat-crumb truncate chat-sub-project" title={detail.project.name}>{detail.project.name}</span>
              <span className="chat-crumb-sep" aria-hidden><Icon name="forward" size={14} /></span>
            </span>
          ) : null}
          {editingTitle !== null ? (
            <input
              className="title-edit"
              autoFocus
              value={editingTitle}
              onChange={(e) => setEditingTitle(e.target.value)}
              onBlur={() => rename(editingTitle)}
              onKeyDown={(e) => {
                if (e.key === "Enter") rename(editingTitle);
                if (e.key === "Escape") setEditingTitle(null);
              }}
            />
          ) : staffId ? (
            // A member's session is named by the member, as its own page is: one header, not the
            // chat's title over a second bar that said who it was.
            <StaffWho staffId={staffId} />
          ) : (
            <span className="chat-title-line">
              <span className="chat-title truncate" title={detail?.title}>{detail?.title ?? "…"}</span>
              <HostMark env={detail?.env} />
              <BypassMark on={!!detail?.bypass} />
              <NativeMark vendor={native} />
              <PrivateBadge on={isPrivate(detail)} />
            </span>
          )}
          {detail && (
            <span className="chat-sub">
              {detail.imported && <span className="truncate chat-sub-from">{t("imp.head.from", { name: harnessMeta(detail.imported.harness, detail.imported.harness_name).name })}</span>}
              {remote && mirror ? <MirrorHead b={remote} mirror={mirror} working={busy && !remotePaused} /> : remote && remoteNow && <RemoteHead b={remote} state={remoteNow} />}
              {compacting ? <CompactionBar c={compacting} />
                : (busy || saving) && !remotePaused ? <LiveBar status={status} saving={saving} base={tail} live={live} workspace={detail.workspace} since={detail.run_started_at} onJump={jumpToBottom} />
                : status === "failed" ? <span className="head-status failed" role="status"><b>{statusWord(status)}</b></span>
                : waitingLine ? <button type="button" className="head-status jobs-pending" onClick={() => (jobsPending > 0 ? panel.open("jobs") : panel.openSubagent(null))} title={waitingLine}><span className="truncate">{waitingLine}</span></button> : null}
              {ahead && <AheadStatus c={ahead} />}
              {folderMove && <MoveLive job={folderMove} compact />}
            </span>
          )}
        </div>
        {!detail && (busy || saving) && <LiveBar status={status} saving={saving} base={tail} live={live} onJump={jumpToBottom} />}
        {offline && <span className="head-status offline">{t("session.reconnecting")}</span>}
        <div className="head-actions">
          {headActions}
          {staffId && <StaffControls projectId={focus!.projectId} staffId={staffId} toast={toast} />}
          {!visit && !mirror && <LiveLinkChip sessionId={id} onOpen={() => setSharing(true)} />}
          {!visit && detail?.share && detail.share.mode !== "local" && (
            <button type="button" className={`chip ${detail.share.mode === "public" ? "bad" : "attn"}`} onClick={() => setSharing(true)}>
              {t(detail.share.mode === "public" ? "session.share.chip.public" : "session.share.chip.key")}
            </button>
          )}
          {!phone && detail && (detail.subagents?.length ?? 0) > 0 && (
            <SubagentsButton detail={detail} on={panel.state.tab === "subagents"} onToggle={() => (panel.state.tab === "subagents" ? panel.close() : panel.openSubagent(null))} />
          )}
          {phone && questionsShown && (
            // A phone has no panel column: the questions open as a sheet from here, with how many wait.
            <button className={`iconbtn questions-headbtn ${waiting ? "attn" : ""}`} onClick={() => panel.open("questions")} aria-label={plural("questions.line", waiting)} title={t("panel.tab.questions")}>
              <Icon name="ask" />
              {waiting > 0 && <span className="count">{waiting}</span>}
            </button>
          )}
          {phone && browserShown && <BrowserHeadButton groups={browsers.groups} onOpen={openBrowser} streaming={panel.state.tab !== "browser"} saving={deviceSaving(true)} />}
          {!visit && !!sessionArtifacts?.length && <ArtifactsButton count={sessionArtifacts.length} on={panel.state.tab === "artifacts"} onToggle={() => (panel.state.tab === "artifacts" ? panel.close() : panel.openArtifact(null))} />}
          {!visit && !mirror && <ComputerButton view={computer.view} onOpen={() => setComputerOpen(true)} />}
          {!noTerminals && <TerminalButton dock={terminalDock} phone={phone} />}
          {/* Search, the panel and the menu close the row in that order on every chat, the three a
              header always has; the buttons before them appear only when there is something to show. */}
          <ChatSearch sessionId={id} onPick={openMessage} />
          {/* Every pane of the split view keeps the switch, so a header does not change its shape under
              the press that focuses it; pressed in another pane, it brings the panel to that pane. */}
          {!phone && <button className={`iconbtn panel-switch ${panel.state.tab ? "on" : ""}`} onClick={() => !panel.state.tab && researchStatus ? panel.open("research") : panel.toggle()} aria-label={t("panel.toggle")} title={t("panel.toggle.title")} aria-pressed={!!panel.state.tab}>
            <Icon name="panel" />
          </button>}
          <OverflowMenu label={t("session.actions")} items={sessionMenu} />
          {split && inGrid && <>
            <button type="button" className="iconbtn split-zoom" onClick={split.onZoom} aria-pressed={split.zoomed}
              aria-label={t(split.zoomed ? "split.restore" : "split.maximise")} title={t(split.zoomed ? "split.restore" : "split.maximise")}>
              <Icon name={split.zoomed ? "shrink" : "expand"} />
            </button>
            <button type="button" className="iconbtn split-close" onClick={split.onClose} aria-label={t("session.closepane")} title={t("session.closepane")}>
              <Icon name="close" />
            </button>
          </>}
        </div>
        {(busy || saving || compacting) && <HeadProgress status={status} compacting={compacting} />}
      </div>}
      {staffId && phone && !pane && <StaffHeader projectId={focus!.projectId} staffId={staffId} toast={toast} release />}
      {staffId && <StaffFacts projectId={focus!.projectId} staffId={staffId} />}
      {!bare && !(phone && !pane) && remote && <RemotePaused b={remote} onCancel={() => cancelPaused(remote.device_name)} />}
      {banner}

      <div ref={body} className="chat-body">
        <div className="chat-main">
          {!phone && panel.state.tab !== "browser" && !(panel.state.expanded && panel.state.tab) && <BrowserPip groups={browsers.groups} onOpen={openBrowser} />}
          <div className="chat-scroll" ref={scroller} onScroll={onScroll} data-files-base={visit ? undefined : sessionBase(id)} data-workspace={detail?.workspace ?? ""}>
            <div className="timeline">
              {!detail && <TurnSkeleton />}
              {/* An imported chat begins with where it came from, above whatever older pages load. */}
              {detail?.imported && <ImportBanner sessionId={id} origin={detail.imported} toast={toast} onPulled={() => void load(true)} />}
              {/* A chat with nothing in it says so where the conversation will be: a blank page above the
                  composer read as one that had not loaded. A screen around the chat that has its own opening words
                  (the Archivist's) hands them in as emptyState and they stand in its place: two empty states stacked
                  pushed the composer off a phone's screen. */}
              {detail && !(canResearch && researchStatus) && !detail.imported && turns.length === 0 && !busy && !sendingMessages.length && (emptyState ?? (
                <div className="chat-empty" role="status">
                  <Icon name="chat" size={20} />
                  <b>{t("session.empty")}</b>
                  <span>{t("session.empty.sub")}</span>
                </div>
              ))}
              {pageable && <div className="sub older-note">{older === "loading" ? t("session.older") : ""}</div>}
              {snapshots?.pruned && (
                <div className="sub older-note">
                  {snapshots.pruned_before ? t("session.pruned.before", { date: absDate(snapshots.pruned_before) }) : t("session.pruned")}
                </div>
              )}
              {unreached && (
                <div className="anchor-note" role="status">
                  <span className="grow">{t(unreached === "far" ? "anchor.far" : "anchor.gone")}</span>
                  <button type="button" className="iconbtn" onClick={() => setUnreached(null)} aria-label={t("common.close")} title={t("common.close")}>
                    <Icon name="close" size={16} />
                  </button>
                </div>
              )}
              <SessionContext.Provider value={sessionCtx}>
                <AwaitingCall.Provider value={approval?.callId ?? ""}>
                <RunSpeeds.Provider value={speeds}>
                <SubagentOpener.Provider value={openSubagentRef}>
                <Windowed
                  keys={turnKeys}
                  scroller={scroller}
                  pinned={() => stick.current}
                  dragging={() => userScrolling.current}
                  onTop={onTopOfList}
                  handle={windowHandle}
                  render={(row) => {
                    if (row === cardIndex) return <Safe>
                      <Research state={researchState} onOpen={() => panel.open("research")}
                        topic={(text) => <UserBubble><Md className="msg-text" text={text} cacheKey={`research:${researchState.run?.id}`} /></UserBubble>} />
                    </Safe>;
                    const i = cardIndex >= 0 && row > cardIndex ? row - 1 : row;
                    return <Safe>
                      {i > 0 && !settled[i].imported && !!settled[i - 1].imported && <HandoffLine at={settled[i].startedAt} />}
                      {/* The newest answer keeps its row of actions in view, as the last thing in the chat
                          and what the operator acts on next; the earlier ones show theirs on hover. */}
                      <TurnView turn={settled[i]} live={false} latest={!busy && i === settled.length - 1} onTurnAction={mirror ? undefined : turnAction} />
                    </Safe>;
                  }}
                />
                {busy && <LiveTurn base={tail} live={live} since={detail?.run_started_at} onTurnAction={mirror ? undefined : turnAction} onRender={pinBottom} />}
                {/* A message the host is holding is drawn once, as its card above the composer, where
                    its Steer and × are; the bubble here would be the same words a second time. */}
                {pendingRows(sendingMessages, detail?.translating).filter((pending) => !sentMessageReachedTranscript(detail?.messages, pending.id) && !queuedInput.some((queued) => queued.id === pending.id)).map((pending) => <PendingMessage key={pending.id} text={pending.text} translating={pending.translating} />)}
                </SubagentOpener.Provider>
                </RunSpeeds.Provider>
                </AwaitingCall.Provider>
              </SessionContext.Provider>
              {canResearch && !researchRun && researchState.loadError && <p role="alert">{researchState.loadError}</p>}
              {flow}
              {/* The agent waiting in its browser is said in the conversation too, with Open, so the
                  request is not only a chip in the bar. */}
              {phone && !pane && panel.state.tab !== "browser" && !browsers.groups.some(loginAsk) && <BrowserNeedsRow groups={browsers.groups} onOpen={openBrowser} />}
              {/* The agent's request to be signed in is answered here, in the conversation that made
                  it; the Browser tab draws the same card, so it is left out while that tab is open. */}
              {panel.state.tab !== "browser" && browsers.groups.some(loginAsk) && (
                <div className="login-stack">{browsers.groups.filter(loginAsk).map((g) => <BrowserLoginCard key={g.id} group={g} toast={toast} />)}</div>
              )}
              {/* Not while the Questions tab is the one open: the cards are already beside the chat,
                  and an "Open" that opens what is on screen had people clicking and waiting for
                  something new to appear. */}
              {questionScope && panel.state.tab !== "questions" && <QuestionsLine count={waiting} onOpen={() => panel.open("questions")} />}
            </div>
          </div>
          {!atBottom && (
            <div className="composer-jump-anchor">
              <button className="jump-down" onClick={jumpToBottom} aria-label={t("session.jump.label")} title={t("session.jump")}>
                <Icon name="down" size={18} />
              </button>
            </div>
          )}
          {phone && !pane && compacting && <div className="ph-compact-row"><CompactionBar c={compacting} /></div>}
          {phone && !pane && !busy && !!detail?.error && (
            // The phone's failed run: the cause, what ran and when, and Retry on the answer the run
            // left — the line above the composer said what went wrong and offered nothing to do.
            <div className="ph-runerror">
              <Banner tone="bad" icon="alert" sub={[shortModel(detail.model, 28), detail.messages.at(-1)?.created_at ? clock(detail.messages.at(-1)!.created_at) : ""].filter(Boolean).join(" · ")}
                action={retrySeq !== null && !mirror ? <button type="button" className="ph-btn sm primary" onClick={() => void turnAction("retry", retrySeq)}><Icon name="reload" size={16} />{t("turn.retry")}</button> : undefined}>
                {t("session.runerror")}: {detail.error}
              </Banner>
            </div>
          )}
          {!(phone && !pane) && !busy && !!detail?.error && (
            <div className="runerror" role="status" aria-label={t("session.runerror")}>
              <Icon name="question" size={14} /><span><b>{t("session.runerror")}: </b>{detail.error}</span>
            </div>
          )}
          <ComputerBanner sessionId={id} />
          <SettingNoticeLines sessionId={id} />
          {staffId && <StaffMessages staffId={staffId} />}
          {/* A draft written before the first session read would bind to an empty model and workspace,
              then ask for target approval when those initial values arrived. */}
          {/* Words selected in one of the agent's answers can be replied to from a pill over them: the
              reply waits in this composer as a card, and the side question can take the passage instead. */}
          {detail?.id === id && <SelectionReply sessionId={id} scroller={scroller} phone={phone} toast={toast}
            onAskAside={mirror || bare || embedded || visit || main || orchestrating || detail?.prompt_coach_of || detail?.btw_of ? undefined
              : (quote) => openBtw("", `${quote.split("\n").map((line) => (line ? `> ${line}` : ">")).join("\n")}\n\n`)} />}
          {detail?.id === id && mirror && away && remote && <MirrorAway b={remote} mirror={mirror} toast={toast} />}
          {detail?.id === id && !away && <Composer
            ref={composer}
            above={orchestrating ? <>{showGoalLine && <GoalStrip projectId={focus!.projectId} />}<ReplyChip sessionId={id} /></> : mirror ? <MirrorTasks todos={mirror.todos} /> : <>{!visit && <ChatGoalStrip sessionId={id} goal={detail?.goal} onChanged={goalChanged} toast={toast} />}<TalkApprovals sessionId={id} talks={agentTalks} guestHeld={guestHeld} polls={agentPolls} phone={phone} toast={toast} /></>}
            beside={<>{chromeApprovalsShown(detail, browsers.user) && <ApprovalChip key={id} sessionId={id} toast={toast} />}<ContextChip sessionId={id} /></>}
            sessionId={id}
            // A turn parked for its computer reads "waiting", the word a question uses, but nothing is
            // asked: the composer would say "Reply to the agent…". A message written now is queued for
            // the turn, so the field says that instead.
            status={remotePaused && status === "waiting" ? "idle" : status}
            onSend={send}
            interrupts={!mirror}
            onStop={stop}
            // The terminal knows its own commands: a line that starts with a slash goes to it as it is typed.
            commands={mirror ? NO_COMMANDS : commands}
            skills={mirror ? undefined : skills}
            mirror={mirror ? { view: mirror, onChooseModel: (model, effort) => void chooseMirrorModel(model, effort) } : undefined}
            onCommand={runCommand}
            model={detail?.model ?? ""}
            fallback={detail?.fallback ?? null}
            onChooseModel={chooseModel}
            thinking={detail?.thinking}
            reasoningEffort={detail?.reasoning_effort}
            onChooseEffort={chooseEffort}
            account={detail?.account_upstream ? { upstream: detail.account_upstream, chosen: detail.account ?? "", fallback: detail.account_default ?? "", onChoose: chooseAccount } : undefined}
            suggestion={suggestion}
            onSuggestionUsed={() => setSuggestion("")}
            yagni={!!detail?.yagni}
            onYagni={bare || visit || mirror ? undefined : setYagni}
            bypass={!!detail?.bypass}
            onBypass={bare || embedded || visit || mirror ? undefined : setBypass}
            translation={detail?.translation ?? { agent: "", operator: lang(), active: false, explicit: false }}
            translationDefault={detail?.translation ? detail.translation.default ?? (detail.translation.explicit ? undefined : detail.translation.agent) : undefined}
            onAgentLang={bare || visit || mirror ? undefined : chooseAgentLang}
            onCoach={mirror || bare || embedded || visit || main || orchestrating || detail?.prompt_coach_of || detail?.btw_of ? undefined : openCoach}
            onResearch={!canResearch
              ? undefined : (run) => setResearch({ session: id, run })}
            onBtw={mirror || bare || embedded || visit || main || orchestrating || detail?.prompt_coach_of || detail?.btw_of ? undefined : (question) => openBtw(question)}
            place={{ project: detail?.project?.name, workspace: detail?.workspace_name || detail?.workspace, system: !!(detail?.project?.system || detail?.project?.settings.system) }}
            targetProject={detail?.project?.id}
            targetWorkspace={detail?.workspace}
            idlePlaceholder={remotePaused ? t("remote.composer.paused") : focusPlaceholder}
            save={composerSave}
            context={detail?.context ?? null}
            onContext={hasDetails || mirror ? () => panel.open("context") : undefined}
            asr={asr}
            queued={queuedInput}
            onWithdraw={withdraw}
            onEdit={editQueued}
            onSteer={steerNow}
            questions={detail?.pending?.questions ?? null}
            answered={detail?.pending?.answered ?? null}
            onAnswer={answer}
            answerTranslating={heldAnswer(detail?.translating)}
            approval={approval}
            onApprove={approve}
            similar={similar && similar.key === approval?.key ? similar.label : null}
            onApproveSimilar={approveSimilar}
            server={grantServer && grantServer.key === approval?.key ? grantServer.name : null}
            onApproveServer={approveServer}
            onDeny={deny}
            onShowApprovals={() => panel.open("approvals")}
            onPreviewFile={(file) => setPreview({ file })}
            phone={phone}
            toast={toast}
          />}
          {!phone && !bare && !noTerminals && <TerminalDock dock={terminalDock} workspace={detail?.workspace} fileOpener={openTerminalFile} />}
        </div>
      </div>
      {headless && headSlot && detail && (detail.subagents?.length ?? 0) > 0 && createPortal(
        <SubagentsButton detail={detail} on={panel.state.tab === "subagents"} onToggle={() => (panel.state.tab === "subagents" ? panel.close() : panel.openSubagent(null))} />,
        headSlot,
      )}
      {detail && placePanel(split, (
        <Panel
          state={panel.state}
          onTab={panel.open}
          onClose={panel.close}
          onExpand={panel.expand}
          onBack={panel.back}
          onForward={panel.forward}
          root={detail.project?.name ?? t("session.files.crumb")}
          downloadUrl={(e) => downloadHref(e.base, e.path)}
          sheet={phone}
          drag={dragPanel}
          tabs={panelTabs}
          pinned={panel.pinned}
          onPin={phone ? undefined : panel.togglePin}
          onShowEntry={panel.showEntry}
          onCloseEntry={panel.closeEntry}
          onKeepEntry={panel.keepEntry}
          onOpenEntry={openPreview}
          onNavigateEntry={panel.replaceCurrent}
          onCloseTool={panel.closeTool}
          attention={waitingRequests.length || (questionsShown && waiting > 0) ? [...(waitingRequests.length ? ["approvals" as PanelTab] : []), ...(questionsShown && waiting > 0 ? ["questions" as PanelTab] : [])] : undefined}
          alongside={[...(researchRun ? ["research" as const] : []), ...(boardOffered && boardFigures.open > 0 ? ["board" as const] : [])]}
          context={panelContext}
          figures={panelFigures}
          lower={!phone && (coach || btw) && sideMode !== "floating" ? { full: sideMode === "full", slot: setSideSlot } : undefined}
          pages={{
            research: canResearch && researchRun && <ResearchPanel key={researchRun.id} session={id} run={researchRun} open={panel.openSubagent} files={() => panel.openFile({ base: sessionBase(id), path: "research/" + researchRun.id, dir: true })} />,
            overview: <Overview sessionId={id} board={chatBoard.tasks} status={overviewStatus} title={detail.title} meta={overviewMeta} rows={overviewRows} usage={panelTabs.includes("usage") ? overviewUsage : null} facts={panelTabs.includes("details") ? overviewFacts : undefined} onDifference={openDifference} jobs={panelTabs.includes("jobs")} onOpen={panel.open}
              goal={visit ? null : detail.goal} onGoal={goalChanged} toast={toast}
              onBoard={boardOffered ? () => panel.open("board") : () => navigate(pathFor("board", null, { scope: "chat", session: id }))}
              onDetails={panelTabs.includes("details") && !panel.state.open.includes("details") ? () => panel.open("details") : undefined} />,
            ...(hasChanges ? { changes: <ChangesPane sessionId={id} listing={chatChanges.data} refresh={chatChanges.refresh} toast={toast} /> } : {}),
            context: <ContextPane detail={detail} busy={busy} onCompact={compact} />,
            usage: <UsagePane sessionId={id} detail={detail} provider={provider} providerUsage={providerUsage} />,
            memory: <MemoryPane sessionId={id} />,
            artifacts: <ArtifactPane artifacts={sessionArtifacts} open={panel.state.artifact ?? null} onOpen={panel.openArtifact} sessionId={id} projectId={detail.project?.id ?? null} toast={toast} />,
            attachments: <AttachmentsPane sessionId={id} onJump={openMessage} />,
            ...(focus ? {
              board: <ProjectBoard projectId={focus.projectId} toast={toast} embedded />,
              brief: <BriefPage projectId={focus.projectId} compact toast={toast} />,
              wakeups: <WakeupsPage projectId={focus.projectId} compact toast={toast} />,
              folders: <FoldersPage projectId={focus.projectId} compact toast={toast} />,
            } : {}),
            ...(boardOffered && !focus ? { board: <ChatBoard sessionId={id} tasks={chatBoard.tasks} projectId={detail.project?.id ?? ""} leaderTitle={detail.subagent_of ? detail.leader_title ?? "" : null}
              taskId={panel.state.task} onTask={panel.openTask} onOpenSession={(chat) => navigate(sessionPath(chat))} toast={toast} /> } : {}),
            ...(questionScope ? { questions: <QuestionsPanel scope={questionScope} toast={toast} /> } : {}),
            approvals: <ApprovalsList waiting={waitingRequests} phone={phone} toast={toast}
              onOpenBrowser={(owner) => (owner === id ? openBrowser() : navigate(`${sessionPath(owner)}?panel=browser`))}
              onAnswered={(r) => { setSeenCalls((k) => new Set(k).add(`request:${r.id}`)); refreshSoon("state"); }} />,
            sources: <SourcesPanel key={sourcesOf ?? ""} sources={shownSources} />,
            notes: <Suspense fallback={null}><NotesPanel sessionId={id} project={isProject(detail.project) ? { id: detail.project.id, name: detail.project.name } : null} phone={phone} toast={toast} /></Suspense>,
            browser: <BrowserTab groups={browsers.groups} toast={toast} phone={phone} sessionId={id ?? undefined} user={browsers.user} />,
            agents: <AgentsTab sessionId={id} talks={agentTalks} guestHeld={guestHeld} polls={agentPolls} loaded={talksLoaded} toast={toast} />,
            subagents: <SubagentsTab
              leaderId={id}
              place={headless}
              selected={panel.state.sub}
              onSelect={panel.openSubagent}
              onOpenFull={(child) => navigate(sessionPath(child))}
              asks={asksByHelper}
              onAsks={() => panel.open("approvals")}
              toast={toast}
              chat={(child) => <SubagentTranscript key={child} id={child} onPreview={openPreview} toast={toast} />}
            />,
          }}
          // The tabs say how much is behind them: jobs still running, notes kept beside the chat.
          // The open Board says its "done of all" in its own heading; the tab says it only while closed.
          badges={{ ...(waitingRequests.length ? { approvals: waitingRequests.length } : {}), ...(boardOffered && boardFigures.all > 0 && panel.state.tab !== "board" ? { board: boardTag } : {}), ...(questionsShown && waiting ? { questions: waiting } : {}), ...(runningSubagents ? { subagents: runningSubagents } : {}), ...(talksWaiting ? { agents: talksWaiting } : {}), ...(detail.background_count ? { jobs: detail.background_count } : {}), ...(notesCount ? { notes: notesCount } : {}) }}
          marks={{ ...(browserShown ? { browser: browserShown.needs_you ? "attn" : browserShown.acting ? "busy" : undefined } : {}), ...(guestHeld.length > 0 || agentTalks.some((talk) => talk.state !== "closed" && talk.held > 0) ? { agents: "attn" as const } : {}) }}
          details={hasDetails ? (ids) =>
            <SessionDetails
              ids={ids}
              id={id}
              role={orchestrating ? "orchestrator" : main ? "main" : "session"}
              detail={detail}
              busy={busy}
              schedules={schedules}
              provider={provider}
              providerUsage={providerUsage}
              onOpen={onOpen}
              toast={toast}
              reload={load}
              focus={detailsFocus?.page}
              focusKey={detailsFocus?.n}
              on={{
                rename,
                openPicker,
                compact,
                clearHistory,
                remove,
                exportMarkdown,
                loopAction,
                scheduleAction,
                move: () => setMoving(true),
                showLog: (line, text) => setCommandResult({ line, text }),
                openFiles: () => panel.open("files"),
                openTool: panel.open,
                openModel: orchestrating ? undefined : openPicker,
              }}
              effort={effortText}
            />
          : undefined}
          files={hasDetails && panelTabs.includes("files") ? <Explorer key={id} base={sessionBase(id)} sessionId={id} rootPath={detail?.workspace} env={detail?.env} upload={!orchestrating} folders={paneFolders} home={detail?.folder_id} onPreview={glanceFile} onOpen={openPreview} onOpenFolder={(src) => panel.openFile({ ...src, dir: true })} onMention={orchestrating ? undefined : (text) => composer.current?.mention(text)} onOpenBeside={(src) => ("file" in src ? openPreview(src) : panel.openBeside(src))} toast={toast} refresh={filesGeneration} written={producedFiles(turns.at(-1)?.activity ?? []).filter((f) => f.how === "wrote").map((f) => { const place = placeOf(f.path, detail.workspace); return place && !place.folder ? place.rel : ""; })} /> : undefined}
          jobs={hasDetails ? <JobsTab sessionId={id} messages={detail.messages} onOpen={panel.openFile} onPreview={openPreview} openJob={jobOpen} onOpenJob={setJobOpen} /> : undefined}
        />
      ))}

      <TerminalFull dock={terminalDock} phone={phone} workspace={detail?.workspace} fileOpener={openTerminalFile} />
      <TerminalSheet dock={terminalDock} workspace={detail?.workspace} />

      {commandResult && (
        <Sheet title={commandResult.line} onClose={() => setCommandResult(null)} size="md" className="command-result-sheet">
          <pre className="diff" style={{ whiteSpace: "pre-wrap" }}>{commandResult.text}</pre>
        </Sheet>
      )}

      {promoting && detail && <MakeProjectSheet project={detail.project} title={detail.title} onClose={() => setPromoting(false)} onMade={() => load(true)} />}
      {movingFolder && detail && sessionFolder && <MoveFolderSheet projectId={detail.project.id} folder={sessionFolder} onClose={() => setMovingFolder(false)} toast={toast} />}
      {moving && detail && <MoveSessionSheet sessionId={id} current={detail.project.id} currentOwn={!!detail.workspace_own} onClose={() => setMoving(false)} onMoved={() => load(true)} toast={toast} />}

      {guesting && <GuestLinksSheet sessionId={id} toast={toast} onClose={() => setGuesting(false)} />}
      {sharing && <ShareSheet sessionId={id} share={detail?.share} onClose={() => setSharing(false)} onChanged={(share) => setDetail((current) => (current ? { ...current, share } : current))} toast={toast} />}

      {preview && <FilePreview src={preview} onClose={() => setPreview(null)} />}

      {gallery && <FileGallery sources={gallery.items} start={gallery.index} onClose={() => setGallery(null)} onPanel={showInPanel} />}

      {receipt && <ReceiptDialog sessionId={id} receipt={receipt} onClose={() => setReceipt(null)} />}

      {computerOpen && <ComputerSheet sessionId={id} onClose={() => setComputerOpen(false)} />}
      {phoneSheet === "menu" && <SessionMenuSheet tiles={phoneTiles} rows={phoneRows} onClose={() => setPhoneSheet(null)} />}
      {phoneSheet === "search" && <SearchSheet sessionId={id} onPick={openMessage} onClose={() => setPhoneSheet(null)} />}
      {phoneSheet === "rename" && <RenameSheet title={detail?.title ?? ""} onSave={(title) => { setPhoneSheet(null); void rename(title); }} onClose={() => setPhoneSheet(null)} />}

      {(coach || btw) && (
        <SideChats parentId={id} phone={phone} coach={coach} btw={btw} active={sideActive} onActive={setSideActive} onClose={closeSide}
          mode={sideMode} onMode={setSideMode} slot={sideSlot} toast={toast}
          onInsert={(prompt) => composer.current?.replace(prompt)}
          onOpenFile={hasDetails && panelTabs.includes("files") ? (path) => openPreview({ base: sessionBase(id), path }) : undefined}
          chat={(sideId, options) => <SessionScreen key={sideId} id={sideId} onBack={() => closeSide(sideActive)} toast={toast} bare {...options} />} />
      )}

    </div>
    </PaneKeys.Provider>
    </ComposeTarget.Provider>
    </FocusChatContext.Provider>
  );
}

/**
 * The header's way to the Subagents tab: how many helpers the session has, and a live dot while one
 * works. It used to open a popover listing them, which was the tab's list a second time with nothing
 * of their conversations; now it opens and closes the tab itself, and the count keeps the helpers in
 * sight while the panel is closed or on another tab. A helper's own chat has no button: the line
 * under its title leads back to the leader.
 */
function SubagentsButton({ detail, on, onToggle }: { detail: SessionDetail; on: boolean; onToggle: () => void }) {
  const children = detail.subagents ?? [];
  const running = children.filter((child) => child.running).length;
  const label = `${t("session.subagents.open")}: ${plural("session.subagents", children.length)}${running ? t("session.subagents.working", { n: running }) : ""}`;
  return (
    <button className={`iconbtn subagents-trigger ${on ? "on" : ""}`} onClick={onToggle} aria-label={label} title={label} aria-pressed={on}>
      <Icon name="spawn" />
      <span className="subagents-count">{children.length}</span>
      {running > 0 && <span className="subagents-live" aria-hidden="true" />}
    </button>
  );
}

/** The chat's artifacts (its pages and designs), in the header's own form: a glyph with how
 *  many, the name in the tooltip. A labelled button ("Chat artifacts (2)") was the widest thing in the
 *  row and pushed the title and the run's state under the buttons. It opens and closes the panel's
 *  Artifacts tab, as the helpers' button does its tab, so what the agent made is looked at beside the
 *  conversation it was made for rather than in its place. */
function ArtifactsButton({ count, on, onToggle }: { count: number; on: boolean; onToggle: () => void }) {
  const label = `${t("artifacts.session")} (${count})`;
  return (
    <button type="button" className={`iconbtn artifacts-trigger ${on ? "on" : ""}`} aria-label={label} title={label} aria-pressed={on} onClick={onToggle}>
      <Icon name="shapes" />
      <span className="artifacts-count" aria-hidden="true">{count}</span>
    </button>
  );
}

class Safe extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? <div className="note">{t("session.norender")}</div> : this.props.children;
  }
}

function shortModel(name?: string, max = 18): string {
  if (!name) return t("session.model.none");
  const short = name.split("/").pop()!.replace(/^deepseek-/, "").replace(/\s*\(.*\)$/, "");
  return short.length > max ? `${short.slice(0, max - 1)}…` : short;
}

// ── turns ─────────────────────────────────────────────────────────────────────────────────

// The windowed list unmounts a turn as soon as it leaves the overscan band, so what the reader
// opened cannot live in the component: a step expanded and a long result fetched would both be gone
// two screens later, and the result fetched again on the way back. It is held here instead, keyed by
// session and by the row, and read back when the row mounts again — the same reason the markdown
// render cache is module-level. What a session held is dropped when the screen leaves it.
const disclosed = new Map<string, { open?: boolean; full?: FullResult | null }>();

function remember(key: string, patch: { open?: boolean; full?: FullResult | null }): void {
  disclosed.set(key, { ...disclosed.get(key), ...patch });
}

function forgetDisclosed(sessionId: string): void {
  const prefix = `${sessionId}:`;
  for (const key of [...disclosed.keys()]) if (key.startsWith(prefix)) disclosed.delete(key);
}

/** `useState` for a disclosure that has to survive its row leaving the window. */
function useDisclosed(key: string, initial: boolean): [boolean, (next: boolean | ((o: boolean) => boolean)) => void] {
  const [open, set] = useState(() => disclosed.get(key)?.open ?? initial);
  const write = useCallback(
    (next: boolean | ((o: boolean) => boolean)) => {
      set((o) => {
        const now = typeof next === "function" ? next(o) : next;
        remember(key, { open: now });
        return now;
      });
    },
    [key],
  );
  return [open, write];
}

function stepCount(items: Activity[]): number {
  return items.filter((a) => a.kind === "tool").length;
}

/**
 * Which subscription account answered, on an endpoint that has more than one.
 *
 * Quiet while the turn stayed on one account; marked, with the account it left and why, when a call of
 * it was refused for its limit and moved on, because that move also cost the turn its prompt cache.
 */
function AccountChip({ account }: { account: TurnAccount }) {
  const name = account.label || account.id;
  const moved = account.movedFrom;
  const reason = moved ? (DICT[`accounts.reason.${moved.reason}`] ? t(`accounts.reason.${moved.reason}`) : moved.reason) : "";
  return (
    <div className="fallback-note" data-turn-account={account.id}>
      <span className={`chip ${moved ? "attn" : ""}`} title={moved ? t("accounts.turn.moved.why", { from: moved.label || moved.id, reason }) : undefined}>
        <Icon name="user" size={14} />
        <span className="truncate">{moved ? t("accounts.turn.moved", { to: name, from: moved.label || moved.id }) : t("accounts.turn", { name })}</span>
      </span>
    </div>
  );
}

/**
 * The one line that says this answer is not the configured model's.
 *
 * It sits above the answer rather than under it, because it changes how the answer is read and the
 * reader has to have it before the text. Folded, it is the two names; opened, the reason the run
 * moved and the way to the calls themselves, which the Usage screen already lists per model.
 */
function FallbackChip({ fallback }: { fallback: ModelFallback }) {
  const [open, setOpen] = useState(false);
  const reason = DICT[`session.model.reason.${fallback.reason}`] ? t(`session.model.reason.${fallback.reason}`) : fallback.reason;
  return (
    <div className="fallback-note">
      <button className="chip attn" onClick={() => setOpen((o) => !o)}>
        <Icon name="model" size={14} />
        <span className="truncate">{t("session.model.fallback.turn", { to: fallback.to, from: fallback.from })}</span>
        <Chevron open={open} size={12} />
      </button>
      {open && (
        <div className="sub">
          {t("session.model.fallback.why", { from: fallback.from, to: fallback.to, reason })}{" "}
          <a href={pathFor("usage")} onClick={(e) => { e.preventDefault(); navigate(pathFor("usage")); }}>
            {t("session.model.fallback.calls")}
          </a>
        </div>
      )}
    </div>
  );
}

/** The orchestrator's folded line: its steps in the project's words, each named once ("Task created,
 *  Assigned, Asked you"), then whatever else it called in the ordinary words. */
function stepLine(items: Activity[]): string {
  const tools = items.filter((a): a is ToolItem => a.kind === "tool");
  const verbs = [...new Set(tools.map((item) => stepDescription(item)?.verb).filter((v): v is string => !!v))];
  const rest = familyLine(tools.filter((item) => !stepDescription(item)));
  return [verbs.join(", "), rest.charAt(0).toLowerCase() + rest.slice(1)].filter(Boolean).join(", ");
}

/** The folded line's summary of the work: "read 2 files, ran 3 commands and 4 more". */
function familyLine(items: Activity[]): string {
  const { named, more } = familyCounts(items);
  if (!named.length) return "";
  const parts = named.map(({ family, n }) => (DICT[`turn.family.${family}`] ? plural(`turn.family.${family}`, n) : t("turn.family.other", { name: family, n })));
  const text = parts.join(", ") + (more > 0 ? ` ${plural("turn.family.more", more)}` : "");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** What a system note is called on its one line. */
function noteTitle(note: SystemNote): string {
  if (note.kind === "loop") {
    const head = note.iteration === undefined ? t("turn.note.loop.plain") : note.total ? t("turn.note.loop.of", { n: note.iteration, total: note.total }) : t("turn.note.loop", { n: note.iteration });
    return [head, note.cadence, t("turn.note.instruction")].filter(Boolean).join(" · ");
  }
  if (note.kind === "peer") return t("turn.note.peer", { origin: note.origin });
  if (note.kind === "other") return t("turn.note.other", { origin: note.origin });
  if (note.kind === "subagent" && note.notice) return t(`turn.note.subagent.${note.notice.state}`, { name: note.origin });
  if (note.kind === "subagent") return t("turn.note.subagent", { name: note.origin });
  if (note.kind === "page") return t("turn.note.page", { slug: note.origin });
  return t(`turn.note.${note.kind}`);
}

/** A loop's wake-up, a schedule's prompt, a reminder: one folded line, never a bubble. */
function SystemNoteRow({ note, cacheKey, run, translation }: { note: SystemNote; cacheKey?: string; run?: { folded: boolean; toggle: () => void }; translation?: MessageTranslation | null }) {
  // The task a helper was given is what its conversation is about: open, where a wake-up is folded.
  const [open, setOpen] = useState(note.kind === "task");
  // Answers to side questions in a translated chat: the operator's words, and what the agent got on request.
  const [agentSide, setAgentSide] = useState(false);
  const body = agentSide && translation?.alternate ? translation.alternate : note.body;
  const openSubagent = useContext(SubagentOpener);
  const subagentLink = openSubagent && (note.kind === "subagent" || note.kind === "subagents");
  // Said where the operator looks, not folded: a helper the cap holds back, and what lets it go on.
  const way = note.notice?.budget ? t("subagents.budget.way") : "";
  return (
    <div className={`sysnote ${note.kind}${note.notice ? " notice" : ""}`}>
      <div className="sysnote-row">
      <button type="button" className="sysnote-head" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <Icon name={note.kind === "loop" ? "loop" : note.kind === "schedule" || note.kind === "reminder" ? "clock" : note.kind === "subagent" || note.kind === "subagents" || note.kind === "task" ? "spawn" : note.kind === "answers" ? "ask" : "compact"} size={14} />
        <span className="truncate">{noteTitle(note)}</span>
        <Chevron open={open} />
      </button>
      {subagentLink && <button type="button" className="sysnote-open" onClick={() => openSubagent(note.kind === "subagent" ? { name: note.origin } : null)}>{t(note.kind === "subagent" ? "subagents.open.one" : "subagents.open.all")}</button>}
      {run && <button type="button" className="run-disclosure" onClick={run.toggle} aria-expanded={!run.folded} aria-label={t(run.folded ? "turn.run.show" : "turn.run.hide")} title={t(run.folded ? "turn.run.show" : "turn.run.hide")}>
        <span>{t(run.folded ? "turn.run.show" : "turn.run.hide")}</span><Chevron open={!run.folded} />
      </button>}
      </div>
      {way && <p className="sysnote-way">{way}</p>}
      {open && <Md className="sysnote-body" text={body} cacheKey={cacheKey && `${cacheKey}${agentSide ? "a" : ""}`} />}
      {open && translation && <OutgoingTranslation translation={translation} agentSide={agentSide} onFlip={() => setAgentSide(!agentSide)} />}
    </div>
  );
}

type SendingMessage = { id: string; text: string; translating: string; acked: boolean };

function readTranslating(raw: unknown): TranslatingMessage[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter((it): it is TranslatingMessage => !!it && typeof it === "object" && typeof (it as TranslatingMessage).id === "string");
}

/**
 * The operator's messages on their way, as the conversation draws them under the last turn: this window's
 * own sends, and the host's list of messages still with the translator, which is all a window opened (or
 * reloaded) meanwhile has. A send of this window is "translating" while its request is out and, once the
 * host acknowledged it, for as long as the host lists it.
 */
export function pendingRows(sending: SendingMessage[], host: TranslatingMessage[] | undefined): { id: string; text: string; translating: string }[] {
  // Answers are the question card's to draw, and side answers the Questions tab's; only messages are bubbles.
  const listed = (host ?? []).filter((h) => (h.kind ?? "message") === "message");
  const own = sending.map((m) => ({ id: m.id, text: m.text, translating: m.translating && (!m.acked || listed.some((h) => h.id === m.id)) ? m.translating : "" }));
  const others = listed.filter((h) => !sending.some((m) => m.id === h.id)).map((h) => ({ id: h.id, text: h.text, translating: h.to }));
  return [...own, ...others];
}

/** The operator's answer to the waiting question while the translator has it, as the question card draws it. */
export function heldAnswer(host: TranslatingMessage[] | undefined): { text: string; to: string } | null {
  const held = (host ?? []).find((h) => h.kind === "answer");
  return held ? { text: held.text, to: held.to } : null;
}

/** A message sent and not yet in the transcript; while the translator has it, it says so under the words. */
function PendingMessage({ text, translating }: { text: string; translating: string }) {
  return (
    <div className="turn">
      <div className="turn-content">
        <div className="msg-wrap">
          <div className={`msg user${translating ? " translating" : ""}`} data-pending={translating ? "translating" : "sent"}>
            <UserWords text={text} />
            {translating && (
              <span className="msg-translation pending" role="status" data-translation="out-pending">
                <span className="live-dot" />{t("translation.out.pending", { lang: translating.toUpperCase() })}
              </span>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

/** Under the operator's words when the agent got them in another language: a switch to what it got, or
 *  the mark that the translator failed and they went as written. */
function OutgoingTranslation({ translation, agentSide, onFlip }: { translation: MessageTranslation; agentSide: boolean; onFlip: () => void }) {
  if (translation.state === "failed") {
    return <span className="msg-translation failed" data-translation="out-failed" title={translation.error || undefined}>{t("translation.out.failed")}</span>;
  }
  if (!translation.alternate) return null;
  return (
    <button type="button" className="msg-translation" data-translation="out" aria-pressed={agentSide} onClick={onFlip}>
      {agentSide ? t("translation.out.mine") : t("translation.out.agent", { lang: translation.to.toUpperCase() })}
    </button>
  );
}

/** The "N sources" button under an answer that cited or read the web; it opens the Sources tab on this turn. */
function TurnSources({ turn }: { turn: Turn }) {
  const { openSources } = useContext(SessionContext);
  const sources = useTurnSources(turn.answer, turn.activity);
  if (!openSources) return null;
  return <SourcesButton sources={sources} onOpen={() => openSources(turn.key)} />;
}

const TurnView = memo(function TurnView({ turn, live, latest = false, runStart = null, onTurnAction }: { turn: Turn; live: boolean; latest?: boolean; runStart?: number | null; onTurnAction?: (kind: "revert" | "fork" | "retry", seq: number) => void }) {
  const { id: sessionId, workspace, folders, preview, toast, link, compose, translateInto, native } = useContext(SessionContext);
  const focusChat = useFocusChat();
  const [folded, setFolded] = useDisclosed(`${sessionId}:run:${turn.key}`, false);
  const split = useReplies() === "split";
  // Which side of a translated exchange is on the screen: by default the operator's language, both for
  // what they wrote and for the answer; each flips to the agent's side on its own.
  const [agentWords, setAgentWords] = useState(false);
  // The answer in the operator's language: the automatic translation, or one asked for under it.
  const asked = useAskedTranslation({ sessionId, seq: turn.answerSeq, text: turn.answer, translation: turn.answerTranslation, live, into: translateInto });
  if (turn.summary) return <SummaryBlock message={turn.summary} />;
  // A goal's line with no turn before it to stand under (the transcript's first row, or after a summary).
  if (!turn.user && !turn.answer && !turn.activity.length && (turn.goalEvents?.length || turn.notices?.length)) return <>{turn.goalEvents?.map((event, i) => <GoalEventLine key={i} event={event} />)}{turn.notices?.map((notice, i) => <MirrorNoticeLine key={i} notice={notice} />)}</>;
  // A live turn counts from the run's start as the host has it (a run resumed after a question starts
  // again from the answer); a settled one from its first message to its last.
  const elapsed = live ? Math.max(0, Date.now() - (runStart ?? turn.startedAt)) : turn.endedAt - turn.startedAt;
  const summary = activitySummary(turn, live, Date.now());
  const activeTool = live ? [...turn.activity].reverse().find((item) => item.kind === "tool" && item.running) as ToolItem | undefined : undefined;
  const activeAction = activeTool ? describe(activeTool) : null;
  const currentAction = live && turn.providerWait
    ? t("session.status.providerWait")
    : summary.staleSeconds >= 30
    ? t("session.status.stale", { n: summary.staleSeconds })
    : activeAction
      ? `${activeAction.verb}${activeAction.detail ? ` · ${activeAction.detail}` : ""}`
    : live
      ? t(turn.answer ? "session.status.responding" : "session.status.preparing")
      : "";
  // History deletion is available even when the optional file checkpoint has expired.
  const canRevert = turn.user?.seq != null;
  const seq = turn.user?.seq ?? null;
  const settled = !!seq && !!onTurnAction && !live;
  const inbound = turn.user?.origin?.startsWith("inbound:") ? turn.user.origin.slice(8) : "";
  // A stranger's words, over an agent link: a card of their own, never the operator's bubble.
  const fromGuest = !!turn.user && (!!turn.user.guest || !!turn.user.origin?.startsWith("guest:"));
  const fromPage = turn.user?.origin?.startsWith("page:") ? turn.user.origin.slice(5) : "";
  // The operator's words alone: the files are drawn above the bubble, so the list written for the model goes.
  const outgoing = turn.user?.translation?.direction === "out" ? turn.user.translation : null;
  const words = turn.user ? withoutAttachedList(agentWords && outgoing?.alternate ? outgoing.alternate : turn.user.text) : "";
  const answer = asked.text;
  const answerKey = asked.key;
  // A message that was only files has no bubble, unless something else is said in one.
  const bubble = !!turn.user && !!(words.trim() || inbound || fromPage || turn.user.images_elsewhere || turn.user.visitor || turn.user.goal || turn.user.yagni || turn.user.reply_to || turn.user.secrets?.length);
  const files = live ? null : turnFiles(turn.activity, workspace, folders);
  // Split, every text the agent wrote between its steps is a reply of its own and cuts the steps
  // into blocks around it; merged, the texts fold into one block of steps with the tool calls.
  const segments: Segment[] = split ? splitActivity(turn.activity) : turn.activity.length || live ? [{ kind: "work", items: turn.activity }] : [];
  // While the run works past its last reply there is a block for what it is doing now to live in.
  if (split && live && !turn.answer && segments.at(-1)?.kind !== "work") segments.push({ kind: "work", items: [] });
  let lastWork = -1;
  segments.forEach((segment, index) => {
    if (segment.kind === "work") lastWork = index;
  });
  // The copy, link and retry row goes under the last text of the turn: the answer, or, when the
  // turn ended on a step, the last reply before it.
  const closing = closingText(turn, segments, live);
  const answered = answerTime(turn, closing, live);
  // The time and the speed go together: both belong to a turn that finished with an answer.
  const answeredStamp = answered ? <><MessageTime at={answered.at} took={answered.took} /><TurnSpeed runId={turn.runId} /></> : undefined;
  // A fork is a new session, which a live link's visitor could not open: their rows leave it out.
  const forkable = !inShare();
  // Copy (drawn by the row itself), retry and fork first, the three an answer always offers; then the
  // link, the translation and the reply; the one undoing action waits behind the menu.
  // A native chat's history is the vendor client's: what would rewrite it here stays in the row, greyed
  // out with the reason, rather than vanishing or pressing into nothing.
  const historyOff = native ? t("native.history.off", { vendor: vendorName(native) }) : undefined;
  const answerActions = (text: string, answerSeq: number | undefined, translate?: MessageAction | null): MessageAction[] => [
    ...(answerSeq && onTurnAction ? [{ icon: "reload" as IconName, label: t("turn.retry"), off: historyOff, onSelect: () => onTurnAction("retry", answerSeq) }] : []),
    ...(settled && forkable ? [{ icon: "fork" as IconName, label: t("session.fork.action"), off: historyOff, onSelect: () => onTurnAction!("fork", seq!) }] : []),
    ...(seq ? [{ icon: "link" as IconName, label: t("turn.link"), ticks: true, onSelect: copyLink }] : []),
    ...(translate ? [translate] : []),
    ...(answerSeq && focusChat?.reply ? [{ icon: "reply" as IconName, label: t("reply.action"), onSelect: () => focusChat.reply!({ seq: answerSeq, excerpt: excerptOf(text) }) }] : []),
  ];
  const turnMenu: MenuItem[] | undefined = settled && canRevert
    ? [{ label: t("session.revert.action.menu"), icon: "undo" as IconName, danger: true, disabled: !!historyOff, hint: historyOff, onSelect: () => onTurnAction!("revert", seq!) }]
    : undefined;
  const copyLink = async () => {
    const url = `${window.location.origin}${link}#m${seq}`;
    const ok = await copyText(url);
    if (!ok) toast(url);
    return ok;
  };
  return (
    <div className={`turn ${turn.note?.kind === "loop" ? "loop-turn" : ""} ${folded && !live ? "folded" : ""}`} id={seq ? `m${seq}` : undefined}>
      {/* The project's events the orchestrator was woken with are the news of the chat: a card, open. */}
      {/* A member's steps for the operator are a note of the host's too, drawn from their fields as a
          card of their own rather than as the markdown the model and the file carry. */}
      {turn.user && turn.note?.kind === "events" && (turn.user.operator_steps
        ? <StepsCard steps={turn.user.operator_steps} seq={seq} onOpen={preview} />
        : <EventCard text={turn.note.body} seq={seq} />)}
      {turn.user && turn.note?.kind === "events" && !turn.user.operator_steps && !live && <KeptFiles text={turn.note.body} onOpen={preview} />}
      {turn.user && turn.note && turn.note.kind !== "events" && <SystemNoteRow note={turn.note} translation={turn.user.translation?.direction === "out" ? turn.user.translation : null} cacheKey={live ? undefined : `n${seq ?? turn.key}`} run={turn.note.kind === "loop" && !live ? { folded, toggle: () => setFolded(!folded) } : undefined} />}
      <div className="turn-content" hidden={folded && !live}>
      {turn.user && !turn.note && (
        <div className={`msg-wrap ${fromGuest ? "guest" : ""}`}>
          <MessageAttachments sessionId={sessionId} items={turn.user.attachments} onOpen={preview} />
          {fromGuest && turn.user && <GuestCard guest={turn.user.guest} text={turn.user.text} />}
          {bubble && !fromGuest && <UserBubble>
            {inbound && <span className="msg-origin">{t("turn.origin.inbound", { source: inbound })}</span>}
            {fromPage && <span className="msg-origin" data-from-page={fromPage}>{t("turn.origin.page", { slug: fromPage })}</span>}
            {turn.user.via === "terminal" && <FromTerminal />}
            {turn.user.visitor && <span className="msg-origin msg-visitor" title={t("turn.visitor.title")}>{turn.user.visitor.name ? t("turn.visitor.named", { name: turn.user.visitor.name }) : t("turn.visitor")}</span>}
            {turn.user.goal && <span className="msg-origin msg-goal" data-goal={turn.user.goal.kind} title={goalMarkTitle(turn.user.goal)}><Icon name="target" size={12} />{goalMarkLabel(turn.user.goal)}</span>}
            {turn.user.yagni && <span className="msg-origin msg-yagni" title={t("turn.yagni.title")}>{t(turn.user.yagni === "on" ? "turn.yagni.on" : "turn.yagni.off")}</span>}
            {turn.user.reply_to && <ReplyQuote reply={turn.user.reply_to} />}
            {!!turn.user.images_elsewhere && <span className="msg-origin">{plural("mirror.images", turn.user.images_elsewhere)}</span>}
            {words.trim() && <UserWords text={words} cacheKey={live ? undefined : `u${seq ?? turn.key}${agentWords ? "a" : ""}`} />}
            {outgoing && <OutgoingTranslation translation={outgoing} agentSide={agentWords} onFlip={() => setAgentWords(!agentWords)} />}
            {turn.user.secrets?.length ? <div className="msg-secrets">{turn.user.secrets.map((secret) => <SecretChip key={secret.name} name={secret.name} scope={secret.scope} />)}</div> : null}
          </UserBubble>}
          {focusChat?.orchestrator && <MessageFate message={turn.user} sessionId={sessionId} projectId={focusChat.projectId} />}
          {/* Under the message, not beside it: a row beside the bubble is off-screen on a phone. */}
          <MessageActions
            text={words || turn.user.text}
            lead={<MessageTime at={turn.user.created_at} />}
            actions={
              settled
                ? ([
                    ...(forkable ? [{ icon: "fork", label: t("session.fork.action"), off: historyOff, onSelect: () => onTurnAction!("fork", seq!) }] : []),
                    ...(canRevert ? [{ icon: "undo", label: t("session.revert.action.menu"), danger: true, off: historyOff, onSelect: () => onTurnAction!("revert", seq!) }] : []),
                  ] as MessageAction[])
                : []
            }
          />
        </div>
      )}
      {segments.map((segment, index) => segment.kind === "work" ? (
        <Fragment key={`w${index}`}>
        <WorkBlock
          disclosure={index === 0 ? `${sessionId}:turn:${turn.key}` : `${sessionId}:turn:${turn.key}:${index}`}
          items={segment.items}
          live={live && index === lastWork}
          elapsed={index === lastWork ? elapsed : null}
          imported={turn.imported}
          current={index === lastWork ? currentAction : ""}
          waiting={live && index === lastWork && !turn.answer && turn.pendingTools === 0 && turn.activity.length > 0}
          orchestrator={!!focusChat?.orchestrator}
          onRetry={!live && onTurnAction ? (retrySeq) => onTurnAction("retry", retrySeq) : undefined}
        />
        {/* Outside the folded steps, right after the step that drew it: a widget is part of the answer,
            and it is drawn as soon as its call returns so the operator can use it while the agent goes on. */}
        <WidgetFrames sessionId={sessionId} widgets={drawnWidgets(segment.items)} toast={toast} compose={compose} />
        </Fragment>
      ) : (
        <Translatable key={`t${index}`} sessionId={sessionId} seq={segment.seq} text={segment.text} translation={segment.translation} live={live} into={translateInto}>
          {(said) => <>
          {/* The model may write a file's line in a message it goes on from, not only in its last. */}
          {turn.media?.length && splitMediaAnswer(said.text, turn.media).some((part) => part.kind === "media") ? (
            <div className="answer interim answer-with-media" data-quote={segment.seq ?? ""}>
              {splitMediaAnswer(said.text, turn.media).map((part, at) => part.kind === "text"
                ? <Md key={`text-${at}`} text={part.text} cacheKey={live ? undefined : `r${turn.key}-${index}-${at}${said.key}`} />
                : <InlineMedia key={part.presentation.id} sessionId={sessionId} presentation={part.presentation} onPreview={preview} />)}
            </div>
          ) : <Md className="answer interim" text={withoutMediaRefs(said.text)} cacheKey={live ? undefined : `r${turn.key}-${index}${said.key}`} quote={segment.seq ?? null} />}
          {/* A note between steps has no row of actions: its "Translate" is a quiet line that shows on hover. */}
          {said.line ?? (closing === segment ? null : said.offer)}
          {!live && <KeptFiles text={segment.text} onOpen={preview} />}
          {closing === segment && <MessageActions shown={latest} text={mediaCopyText(said.text, turn.media ?? [])} actions={answerActions(said.text, segment.seq, said.action)} more={turnMenu} trail={answeredStamp} />}
          </>}
        </Translatable>
      ))}
      {turn.fallback && (turn.answer || live) && <FallbackChip fallback={turn.fallback} />}
      {turn.account && (turn.answer || live) && <AccountChip account={turn.account} />}
      {turn.answer && (turn.media?.length ? (
        <div className={`answer answer-with-media ${live ? "streaming" : ""}`} data-quote={turn.answerSeq ?? ""}>
          {splitMediaAnswer(answer, turn.media).map((part, index) => part.kind === "text"
            ? <Md key={`text-${index}`} text={part.text} cacheKey={live ? undefined : `a${turn.key}${answerKey}-${index}`} />
            : <InlineMedia key={part.presentation.id} sessionId={sessionId} presentation={part.presentation} onPreview={preview} />)}
        </div>
      ) : <Md className={`answer ${live ? "streaming" : ""}`} text={withoutMediaRefs(answer)} cacheKey={live ? undefined : `a${turn.key}${answerKey}`} quote={turn.answerSeq ?? null} />)}
      {turn.answer && asked.line}
      {turn.answer && !live && <KeptFiles text={answer} onOpen={preview} />}
      {turn.answer && !live && <TurnSources turn={turn} />}
      {/* Outside the folded steps: a change that waits for the operator's Apply must be seen without
          opening the turn's work, and it can be answered while the agent is still writing. */}
      {settingsChangeIds(turn.activity).map((id) => <SettingsChangeCard key={id} changeId={id} />)}
      {/* A schedule the agent set, or asks to set, is shown where it was made: a request nobody saw
          is a reminder that never rings, which is how proposals once sat unanswered for days. */}
      {scheduleCardIds(turn.activity).map((id) => <ScheduleCard key={id} itemId={id} sessionId={sessionId} native={native ?? null} />)}
      {files && <TurnFiles sessionId={sessionId} sent={files.sent} changed={files.changed} onOpen={preview} />}
      {/* A page the agent showed is drawn as soon as the call returns, not when the turn ends: the
          point of showing it is that the operator can open it while the agent goes on. */}
      <PageCards pages={turnPages(turn.activity)} />
      <ArtifactCards ids={turnArtifacts(turn.activity)} />
      <SavedToMemory activity={turn.activity} />
      {turn.answer && !live && <MessageActions shown={latest} text={mediaCopyText(answer, turn.media ?? [])} actions={answerActions(answer, turn.answerSeq, asked.action)} more={turnMenu} trail={answeredStamp} />}
      </div>
      {/* Outside the folded content: a loop's turn is folded by default, and this line is the one
          thing about it that must be seen without unfolding it. */}
      {turn.outcome && !live && <RunOutcomeLine outcome={turn.outcome} failures={turn.failures ?? []} recovered={!!turn.recovered} />}
      {/* Outside it too: what became of the chat's goal after this turn is read whether the turn is folded or not. */}
      {turn.goalEvents?.map((event, i) => <GoalEventLine key={i} event={event} />)}
      {turn.notices?.map((notice, i) => <MirrorNoticeLine key={i} notice={notice} />)}
    </div>
  );
});

/**
 * One block of a turn's steps under its folding line. A turn has one when its texts fold into the
 * steps and one between every two replies when they do not; the last block carries the turn's time
 * and what the run is doing now, the earlier ones only what they hold. Each folds on its own and
 * remembers it, and each folds itself away when the run that filled it ends.
 */
function WorkBlock({ disclosure, items, live, elapsed, imported, current, waiting, orchestrator, onRetry }: { disclosure: string; items: Activity[]; live: boolean; elapsed: number | null; imported?: string; current: string; waiting: boolean; orchestrator: boolean; onRetry?: (seq: number) => void }) {
  const always = useContext(StepsOpen);
  const awaiting = useContext(AwaitingCall);
  const [folded, setOpen] = useDisclosed(disclosure, always);
  const holds = !!awaiting && items.some((item) => item.kind === "tool" && item.id === awaiting);
  // Open while it holds the request, whatever was remembered, and back to that once it is answered.
  const open = folded || holds;
  const wasLive = useRef(live);
  useEffect(() => {
    // Activity is opt-in, including during streaming; completion folds the details away — except
    // where the steps are what the reader came for.
    if (wasLive.current && !live && !always) setOpen(false);
    wasLive.current = live;
  }, [live]);
  const steps = stepCount(items);
  // A write the output limit cut is said on the folded line: inside the steps it was a retry nobody saw.
  const cut = items.some((item) => item.kind === "tool" && cutOff(item));
  // The orchestrator's line names what it did in the project's words; a chat's says how long and how
  // many steps, and what kinds of step they were is the list it opens into.
  const families = open || !orchestrator ? "" : stepLine(items);
  const label = elapsed !== null
    ? imported && !live ? t("imp.worked", { name: harnessMeta(imported).name }) : t(live ? "session.activity" : "session.worked", { t: duration(elapsed) })
    : steps > 0 ? plural("session.part.steps", steps) : t("session.reasoning");
  return (
    <>
      <button className={`thinking-head ${holds ? "awaiting" : ""}`} onClick={() => setOpen(!open)} aria-expanded={open}>
        {/* The dots are the run's own mark, drawn while it works; a finished block is a line of words
            and a chevron, which is all the summary of six minutes of work needs to be. */}
        {live && (
          <span className="dots on">
            <i />
            <i />
            <i />
          </span>
        )}
        <span className="worked">{label}</span>
        {current && <span className="activity-current truncate">{current}</span>}
        {elapsed !== null && steps > 0 && <span className="steps">{plural("session.steps", steps)}</span>}
        {families && <span className="families truncate" title={families}>· {families}</span>}
        {holds && <span className="awaiting-badge" data-awaiting>{t("session.awaiting")}</span>}
        {cut && <span className="act-cut" data-cut>{t("tool.cut")}</span>}
        <Chevron open={open} />
      </button>
      {open && (
        <div className="activity">
          <ActivityList items={items} compact={false} onRetry={onRetry} />
          {waiting && <div className="working">{t("session.working")}</div>}
        </div>
      )}
    </>
  );
}

let repliesNow: Prefs["replies"] | null = null;
function subscribeReplies(changed: () => void): () => void {
  const fresh = () => {
    repliesNow = null;
    changed();
  };
  window.addEventListener("daedalus-appearance", fresh);
  window.addEventListener("storage", fresh);
  return () => {
    window.removeEventListener("daedalus-appearance", fresh);
    window.removeEventListener("storage", fresh);
  };
}

/** How the agent's texts between steps are drawn, read once per change rather than once per turn:
 *  six hundred turns each parsing the stored preferences on every token would be the whole frame. */
function useReplies(): Prefs["replies"] {
  return useSyncExternalStore(subscribeReplies, () => (repliesNow ??= readPrefs().replies));
}

/**
 * The operator's bubble. On a phone its text stops at six lines with "Show all" under it: a long
 * voice note filled half the screen and pushed the answer it asked for out of sight. Only the
 * phone's stylesheet caps the height, so the button appears only where the text actually overflows
 * — a desktop never measures an overflow and never shows it.
 */
function UserBubble({ children }: { children: ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  const [over, setOver] = useState(false);
  const [all, setAll] = useState(false);
  useLayoutEffect(() => {
    const text = box.current?.querySelector<HTMLElement>(".msg-text");
    if (!text || all) return;
    const measure = () => setOver(text.scrollHeight > text.clientHeight + 2);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(text);
    return () => observer.disconnect();
  }, [all]);
  return (
    <div ref={box} className={`msg user ${all ? "" : "clamped"} ${over && !all ? "over" : ""}`}>
      {children}
      {over && !all && <button type="button" className="msg-more" onClick={() => setAll(true)}>{t("turn.showall")}<Icon name="chevron" size={14} /></button>}
    </div>
  );
}

/** The closing line of a run that produced no answer: that there is none, why the run stopped, and which
 *  step or compaction tier gave out. Part of the turn, so a "Context summary" drawn after it cannot hide it.
 *
 *  One line however many runs stopped the same way in a row: the host drives a turn again after an
 *  outage, and each attempt that failed used to add a red card of its own. Once a later turn answered,
 *  it is one quiet line: four red cards that stayed red above a working answer read as a current fault. */
function RunOutcomeLine({ outcome, failures, recovered }: { outcome: RunOutcome; failures: RunFailure[]; recovered: boolean }) {
  const pass = outcome.compaction;
  const summariser = Object.entries(pass?.summariser_failures ?? {})
    .map(([kind, count]) => `${kind} ${count}`)
    .join(", ");
  const count = Math.max(1, failures.length);
  const first = failures[0]?.at;
  const last = failures.at(-1)?.at;
  const span = count > 1 && first && last ? (clock(first) === clock(last) ? clock(first) : `${clock(first)}–${clock(last)}`) : "";
  const repeated = count > 1 ? [t("run.outcome.times", { n: count }), span].filter(Boolean).join(" · ") : "";
  // Each stop with what finds it again: when, the engine's word and the provider's class for the
  // failure, and the run's id, which the host's log and its request records are searched by.
  const details = (
    <>
      <ul className="run-outcome-failures">
        {failures.map((f, i) => (
          <li key={f.seq ?? i} className="run-outcome-detail" data-failure title={f.at ? fullTime(f.at) : undefined}>
            {[f.at ? absTime(f.at) : "", [f.errorKind, f.reason].filter(Boolean).join(" · "), f.runId ? t("run.outcome.run", { id: f.runId }) : ""].filter(Boolean).join(" — ")}
          </li>
        ))}
      </ul>
      {outcome.detail && <div className="run-outcome-detail">{failures.at(-1)?.detail || outcome.detail}</div>}
      {pass && (
        <div className="run-outcome-detail">
          {t("run.outcome.compaction", { outcome: pass.outcome || "—" })}
          {summariser && <>{" · "}{t("run.outcome.failures", { list: summariser })}</>}
          {!!pass.floor_dropped && <>{" · "}{t("run.outcome.floor", { n: pass.floor_dropped })}</>}
        </div>
      )}
    </>
  );
  if (recovered) {
    // The line is its own disclosure: one row however narrow the column, the details under it on a click.
    return (
      <details className={`run-outcome recovered cause-${outcome.cause}`} data-recovered>
        <summary className="run-outcome-line" title={t("run.outcome.more")}>
          <Icon name="check" size={14} />
          <span className="truncate">{t(outcome.cause === "provider" ? "run.outcome.recovered.provider" : "run.outcome.recovered")}</span>
          {repeated && <span className="run-outcome-count">{repeated}</span>}
          <span className="chev" aria-hidden><Icon name="forward" size={12} /></span>
        </summary>
        <div className="run-outcome-body">{details}</div>
      </details>
    );
  }
  return (
    <div className={`run-outcome cause-${outcome.cause}`} role="status" aria-label={t("run.outcome.title")}>
      {/* An alert, not a question mark: on the red card a "?" read as a glyph that failed to load. */}
      <Icon name="alert" size={14} />
      <div>
        <b>{t("run.outcome.title")}</b> — {t(`run.outcome.cause.${outcome.cause}`)}
        {repeated && <> · <span className="run-outcome-count">{repeated}</span></>}
        {!!outcome.steps && (
          <div className="run-outcome-detail">
            {outcome.last_tool ? t("run.outcome.steps.last", { n: outcome.steps, tool: outcome.last_tool }) : t("run.outcome.steps", { n: outcome.steps })}
          </div>
        )}
        {/* The engine's own words ("force_compaction", "at_floor") are for whoever debugs the run;
            the sentence above is the explanation, and these wait behind a disclosure. */}
        <details className="run-outcome-more">
          <summary>{t("run.outcome.more")}</summary>
          {details}
        </details>
      </div>
    </div>
  );
}

/** Three turn-shaped blocks while the first read is on its way. */
function TurnSkeleton() {
  return (
    <div className="turn-skeleton" aria-hidden>
      {[0, 1, 2].map((i) => (
        <div key={i} className="turn">
          <div className="skeleton sk-user" style={{ width: `${34 + (i * 13) % 30}%` }} />
          <div className="skeleton sk-line" style={{ width: "38%" }} />
          <div className="skeleton sk-line" style={{ width: `${70 + (i * 9) % 25}%` }} />
          <div className="skeleton sk-line" style={{ width: `${50 + (i * 17) % 40}%` }} />
        </div>
      ))}
    </div>
  );
}

/**
 * The turn the run is writing right now. It reads the stream directly, so a token repaints this
 * component and nothing else: the settled turns above it never hear about it.
 */
function LiveTurn({ base, live, since = null, onTurnAction, onRender }: { base: Turn | null; live: LiveStore; since?: string | null; onTurnAction?: (kind: "revert" | "fork" | "retry", seq: number) => void; onRender?: () => void }) {
  const state = useSyncExternalStore(live.subscribe, live.get);
  useClock(1000);
  useLayoutEffect(() => onRender?.());
  const turn = applyLive(base, state, Date.now());
  // `ended` is the model's full stop. From it the turn reads as written — no cursor under it, no
  // dots over it — whatever the session is still doing behind the answer.
  return (
    <Safe>
      <TurnView turn={turn} live={!state.ended} runStart={runStartOf(since)} onTurnAction={onTurnAction} />
    </Safe>
  );
}

/**
 * A conversation's turns and nothing around them, for a page that reads and follows the session on
 * its own: the extension's side panel. The same turns the chat draws, from the same pieces, so the
 * panel never grows a second way of showing a step. The page keys it by the session's id.
 */
export function TranscriptView({ detail, live, onPreview, toast, onRender, awaiting = "" }: { detail: SessionDetail; live: LiveStore; onPreview: (src: PreviewSource) => void; toast: (text: string) => void; onRender?: () => void; awaiting?: string }) {
  const id = detail.id;
  const status = (detail.status ?? "idle") as Status;
  const busy = status === "running" || status === "waiting";
  const built = useRef<Turn[]>([]);
  const turns = useMemo(() => {
    built.current = buildTurns(detail.messages ?? [], built.current);
    return built.current;
  }, [detail.messages]);
  const tail = busy ? liveBase(turns, detail.run_id) : null;
  const settled = tail ? turns.slice(0, -1) : turns;
  useEffect(() => () => forgetDisclosed(id), [id]);
  const ctx = useMemo(() => ({
    id,
    workspace: detail.workspace ?? "",
    folders: detail.folders ?? NO_FOLDERS,
    preview: onPreview,
    openJobs: () => undefined,
    toast,
    link: sessionPath(id),
    asking: questionsKey(detail.pending?.questions ?? null),
  }), [id, detail.workspace, detail.folders, onPreview, toast, detail.pending?.questions]);
  useLayoutEffect(() => onRender?.(), [detail.messages, onRender]);
  return (
    <div className="timeline panel-chat">
      <SessionContext.Provider value={ctx}>
        <AwaitingCall.Provider value={awaiting}>
        <RunSpeeds.Provider value={detail.run_speeds ?? NO_SPEEDS}>
        {settled.map((turn) => <Safe key={turn.key}><TurnView turn={turn} live={false} /></Safe>)}
        {busy && <LiveTurn base={tail} live={live} onRender={onRender} />}
        </RunSpeeds.Provider>
        </AwaitingCall.Provider>
      </SessionContext.Provider>
    </div>
  );
}

/** How much of a helper's conversation the panel reads: its newest messages. A helper's run is one task,
 *  and the full chat is a button away for the rare one longer than this. */
const SUBAGENT_TAIL = 160;

/**
 * A subagent's conversation as the Subagents tab shows it beside the leader: read-only, following the
 * helper's own event stream so its run is drawn as it happens, every block of steps open. Nothing in it
 * acts on the helper — no composer, no fork or revert — because the leader is the one who talks to it.
 */
export function SubagentTranscript({ id, onPreview, toast, inline = false, fallback }: { id: string; onPreview: (src: PreviewSource) => void; toast: (text: string) => void;
  /** Drawn inside the leader's chat under a quick agent's call: the chat scrolls, not this, and no note about older messages. */
  inline?: boolean;
  /** What stands in when the conversation cannot be read (a pruned helper); the plain note otherwise. */
  fallback?: ReactNode }) {
  const [detail, setDetail] = useState<SessionDetail | null>(null);
  const [failed, setFailed] = useState(false);
  const liveRef = useRef<LiveStore | null>(null);
  if (!liveRef.current) liveRef.current = createLiveStore();
  const live = liveRef.current;
  const box = useRef<HTMLDivElement>(null);
  const seq = useRef(0);
  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const next = await api.get<SessionDetail>(`/api/sessions/${id}?tail=${SUBAGENT_TAIL}`);
      if (mine === seq.current) { setDetail(next); setFailed(false); }
    } catch {
      if (mine === seq.current) setFailed(true);
    }
  }, [id]);
  const soon = useRef<number | null>(null);
  const loadSoon = useCallback(() => {
    if (soon.current) return;
    soon.current = window.setTimeout(() => { soon.current = null; void load(); }, EVENT_COALESCE_MS);
  }, [load]);
  useEffect(() => {
    void load();
    const stop = followSession(id, {
      handle: (event, p) => {
        live.update((state) => liveAfter(state, event, p));
        if (event === "message_start") setDetail((prev) => (prev && prev.status !== "running" ? { ...prev, status: "running", run_id: p.run_id || prev.run_id } : prev));
        if (event === "run_settled") setDetail((prev) => (prev ? { ...prev, status: p.status === "awaiting" ? "waiting" : p.status === "failed" ? "failed" : "idle" } : prev));
        if (event === "message_start" || event === "message_stop" || event === "run_settled" || event === "compaction_completed" || event === "history_cut" || (event === "steer_changed" && p.reason === "consumed")) loadSoon();
      },
      onDrop: () => { live.reset(); void load(); },
    });
    return () => {
      stop();
      if (soon.current) window.clearTimeout(soon.current);
      soon.current = null;
      live.reset();
      forgetDisclosed(id);
    };
  }, [id, live, load, loadSoon]);
  const status = (detail?.status ?? "idle") as Status;
  const busy = status === "running" || status === "waiting";
  useEffect(() => { if (!busy) live.reset(); }, [busy, live]);
  const built = useRef<Turn[]>([]);
  const turns = useMemo(() => {
    built.current = buildTurns(detail?.messages ?? [], built.current);
    return built.current;
  }, [detail?.messages]);
  const tail = busy ? liveBase(turns, detail?.run_id) : null;
  const settled = tail ? turns.slice(0, -1) : turns;
  // The helper's column scrolls, not this list (it is a column of its own so the list of helpers can
  // stand still beside it): it follows the end while the reader is at it, as the chat does, and lands
  // there once when the conversation first arrives.
  const scroller = () => box.current?.closest<HTMLElement>(".subagent-main, .panel-body, .sheet-body") ?? null;
  const landed = useRef(false);
  const follow = useCallback(() => {
    if (inline) return;
    const el = scroller();
    if (!el) return;
    if (!landed.current || el.scrollHeight - el.scrollTop - el.clientHeight < 160) el.scrollTop = el.scrollHeight;
  }, [inline]);
  useLayoutEffect(() => {
    if (!detail) return;
    follow();
    landed.current = true;
  }, [detail?.messages, follow]);
  const ctx = useMemo(() => ({
    id,
    workspace: detail?.workspace ?? "",
    folders: detail?.folders ?? NO_FOLDERS,
    preview: onPreview,
    openJobs: () => undefined,
    toast,
    link: sessionPath(id),
    asking: questionsKey(detail?.pending?.questions ?? null),
  }), [id, detail?.workspace, detail?.folders, onPreview, toast, detail?.pending?.questions]);
  if (!detail) return failed ? <>{fallback ?? <div className="empty">{t("subagents.unreadable")}</div>}</> : <TurnSkeleton />;
  return (
    <div ref={box} className={`timeline subagent-chat ${inline ? "inline" : ""}`} data-subagent={id}>
      {!inline && detail.messages.length >= SUBAGENT_TAIL && <div className="sub older-note">{t("subagents.older")}</div>}
      <SessionContext.Provider value={ctx}>
        <StepsOpen.Provider value={true}>
          {settled.map((turn) => <Safe key={turn.key}><TurnView turn={turn} live={false} /></Safe>)}
          {busy && <LiveTurn base={tail} live={live} onRender={follow} />}
        </StepsOpen.Provider>
      </SessionContext.Provider>
      {!busy && turns.length === 0 && <div className="empty">{t("subagents.idle.empty")}</div>}
    </div>
  );
}

/** The bar over the composer while a run is going: what the agent is on, and for how long.
 *
 *  It stays for the moment after the run, quieter, while the turn is being written down — see
 *  `saving` above the composer. Same bar rather than a second one: the thing it reports on is the
 *  same turn, and a line that appears somewhere else would read as a new event.
 */
/** The run, as one line in the header: dot, word, elapsed, step, what the agent is doing. Clicking it
 *  brings the newest content back into view. The `livebar` classes are what the settle harness watches.
 *  `compact` drops the word and the step count for the side panel, whose line also holds its buttons
 *  in 360 px: the dot already says the state, and the step is what the operator reads. */
export function LiveBar({ status, saving, base, live, workspace, since, onJump, compact = false }: { status: Status; saving: boolean; base: Turn | null; live: LiveStore; workspace?: string; since?: string | null; onJump: () => void; compact?: boolean }) {
  const state = useSyncExternalStore(live.subscribe, live.get);
  useClock(1000);
  if (saving) {
    return (
      <button className="livebar head-status saving" onClick={onJump} role="status" aria-live="polite" title={t("session.jump.step")}>
        <Dot status="idle" />
        <b>{t("session.livebar.saving")}</b>
      </button>
    );
  }
  const now = Date.now();
  const turn = applyLive(base, state, now);
  const steps = stepCount(turn.activity);
  const { tool: running, since: stepSince } = currentStep(turn, state);
  // Two clocks, each said as what it is: the step's own beside the step, the turn's beside the state
  // word. The compact bar has room for one and shows the step's; the turn's is in its title.
  // The run's own start, by the host's clock, when the host says it: the turn's first message is when
  // the operator wrote, and a run resumed after a question starts again from the answer.
  const runStart = runStartOf(since) ?? turn.startedAt;
  const turnTime = duration(Math.max(0, now - runStart));
  const stepTime = stepSince !== null && status !== "waiting" ? duration(Math.max(0, now - stepSince)) : null;
  // A session waiting on the operator has nothing in progress, whatever its last turn holds.
  const step =
    status === "waiting"
      ? t("session.livebar.waiting")
      : running
        ? (() => {
            const d = describe(running, workspace);
            return `${d.verb}${d.detail ? ` ${d.detail}` : ""}`;
          })()
        : state.ended
          ? t("session.livebar.saving")
          : turn.answer
            ? t("session.livebar.writing")
            : state.thinking
              ? t("session.reasoning")
              : t("session.livebar.thinking");
  if (compact) {
    return (
      <button className={`livebar head-status compact ${status}`} onClick={onJump} role="status" aria-live="polite" title={`${step}${stepTime ? ` · ${t("session.livebar.steptime", { time: stepTime })}` : ""} · ${t("session.livebar.turntime", { time: turnTime })}`}>
        <Dot status={status} />
        <span className="truncate">{step}</span>
        {stepTime && <span className="num step-time">{stepTime}</span>}
      </button>
    );
  }
  return (
    <button className={`livebar head-status ${status}`} onClick={onJump} role="status" aria-live="polite" title={t("session.jump.step")}>
      <Dot status={status} />
      <b>{statusWord(status === "waiting" ? "waiting" : "running")}</b>
      <span className="num" title={t("session.livebar.turntime", { time: turnTime })}>{turnTime}</span>
      {steps > 0 && <span>{t("session.livebar.step", { n: steps })}</span>}
      {step && <span className="truncate">· {step}</span>}
      {step && stepTime && <span className="num step-time" title={t("session.livebar.steptime", { time: stepTime })}>{stepTime}</span>}
    </button>
  );
}

/** The host's run start as a clock reading, or null when it gave none or one that does not parse. */
function runStartOf(at: string | null | undefined): number | null {
  if (!at) return null;
  const ms = Date.parse(at);
  return Number.isFinite(ms) ? ms : null;
}

/** The phone bar's second line during a run: the state and how long the turn has taken. */
function LiveSub({ status, base, live }: { status: Status; base: Turn | null; live: LiveStore }) {
  const state = useSyncExternalStore(live.subscribe, live.get);
  useClock(1000);
  const turn = applyLive(base, state, Date.now());
  const waitingNow = status === "waiting";
  return <StateSub tone={waitingNow ? "waiting" : "running"}>{waitingNow ? t("session.phone.waiting") : `${statusWord("running")} · ${duration(Date.now() - turn.startedAt)}`}</StateSub>;
}

/** The 2 px line along the header's bottom edge: a shimmer while a run is on, a measured width while
 *  the history is being compacted. */
function HeadProgress({ status, compacting }: { status: Status; compacting: Compacting | null }) {
  const pct = compacting ? compactionPct(compacting) : null;
  // A session waiting on the operator is not progressing: the line holds still, in the waiting colour.
  const mode = pct !== null ? "measured" : status === "waiting" ? "waiting" : "busy";
  return (
    <div className={`head-progress ${mode}`} aria-hidden>
      <i style={pct === null ? undefined : { width: `${pct}%` }} />
    </div>
  );
}

function compactionPct(c: Compacting): number {
  const parts = c.parts_total > 1 ? Math.round((100 * c.parts_done) / c.parts_total) : 0;
  return c.stage === "writing" ? 97 : c.stage === "merging" ? 88 : c.parts_total > 1 ? Math.round(parts * 0.8) : 35;
}

/** A repaint on a timer, for the elapsed times — and only in the components that show one. */
function useClock(ms: number): void {
  const [, beat] = useState(0);
  useEffect(() => {
    const t = setInterval(() => beat((n) => n + 1), ms);
    return () => clearInterval(t);
  }, [ms]);
}

/** `off` is why the action cannot be taken here: it is drawn greyed out with that reason as its title. */
type MessageAction = { icon: IconName; label: string; danger?: boolean; ticks?: boolean; off?: string; onSelect: () => unknown };

/**
 * When a message was sent or an answer given, as the row under it says it: an age while it is recent,
 * a clock or a date after, and the whole date and time on hover. It reads the page's one minute clock,
 * so the time repaints itself and the turn around it, which is memoised, is left alone.
 */
function MessageTime({ at, took }: { at: string | number; took?: number | null }) {
  const now = useMinute();
  const label = stamp(at, Math.max(now, Date.now()));
  if (!label) return null;
  const whole = fullTime(at);
  const title = took != null ? `${whole} · ${t("turn.time.took", { t: duration(took) })}` : whole;
  return <time className="msg-time" dateTime={new Date(typeof at === "number" ? at : Date.parse(at)).toISOString()} title={title}>{label}</time>;
}

/** The row of small buttons under a message: copy it, and whatever else the turn allows; the rest behind ⋯.
 *  `lead` and `trail` stand before and after the buttons: the message's time, on the side of the row
 *  away from the text it answers to. */
function MessageActions({ text, actions = [], more, lead, trail, shown = false }: { text: string; actions?: MessageAction[]; more?: MenuItem[]; lead?: ReactNode; trail?: ReactNode; shown?: boolean }) {
  // A phone shows the same icons as a desktop, in 44 px targets (chat.css): the word "Copy"
  // beside one icon and every other action behind ⋯ made the turn's commands a hunt.
  const menu = more ?? [];
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    setCopied(await copyText(text));
    window.setTimeout(() => setCopied(false), 1600);
  };
  const controls = useRef<HTMLDivElement>(null);
  const context = useRef<HTMLElement>(null);
  useEffect(() => {
    // The text this row belongs to is the nearest answer above it: a turn whose replies split its
    // steps holds several, and the first of them is not the one the row copies.
    let above = controls.current?.previousElementSibling ?? null;
    while (above && !above.classList.contains("answer")) above = above.previousElementSibling;
    context.current = controls.current?.closest<HTMLElement>(".msg-wrap") ?? (above as HTMLElement | null);
  });
  const { toast } = useContext(SessionContext);
  useContextActions(context, [{ label:t("common.copy"), icon:"copy", onSelect:() => void copy() }, ...actions.map(({ off, ...a }) => (off ? { ...a, disabled: true, hint: off } : a)), ...(more ?? [])]);
  return (
    <div ref={controls} className={`msg-actions ${shown ? "shown" : ""}`}>
      {lead}
      <button className="iconbtn small" onClick={copy} aria-label={t(copied ? "common.copied" : "common.copy")} title={t(copied ? "common.copied" : "common.copy")}>
        <Icon name={copied ? "check" : "copy"} size={16} />
      </button>
      {actions.map((a) => (
        // aria-disabled rather than disabled: a disabled button shows no title in every browser, and the
        // title is the reason. A press says it again in the corner, for a touch screen with no hover.
        <button key={a.label} className={`iconbtn small ${a.danger ? "danger" : ""} ${a.off ? "off" : ""}`} onClick={a.off ? () => toast(a.off!) : a.onSelect}
          aria-label={a.label} aria-disabled={a.off ? true : undefined} data-off={a.off ? "" : undefined} title={a.off ? `${a.label} · ${a.off}` : a.label}>
          <Icon name={a.icon} size={16} />
        </button>
      ))}
      {menu.length > 0 && <OverflowMenu small label={t("turn.more")} items={menu} />}
      {trail}
    </div>
  );
}

function SummaryBlock({ message }: { message: MessageView }) {
  const [open, setOpen] = useState(false);
  const meta = message.compaction;
  // An imported chat starts with the summary of its early part: the other program's own compactions
  // and Daedalus's summary of the turns after them, said as the start of the conversation.
  const imported = message.imported?.harness && meta?.reason === "import";
  return (
    <div className={`summary ${imported ? "imp-summary" : ""}`}>
      <button className="summary-head" onClick={() => setOpen((o) => !o)}>
        <Icon name="compact" /> {imported ? t("imp.summary") : t("session.summary")}
        {imported ? t("imp.summary.meta", { n: meta?.messages ?? 0 }) : meta ? t("session.summary.meta", { n: meta.messages ?? 0, reason: meta.reason }) : ""}
        <Chevron open={open} />
      </button>
      {open && <Md className="summary-body" text={message.text} />}
    </div>
  );
}

/** The verb of a step, in the reader's language: "Ran command", "Выполнил команду". */
function verb(name: string, running: boolean): string {
  return t(`tool.${name}.${running ? "on" : "off"}`);
}

/** Verb + detail for a tool ("Ran command", "Read file"); the icon and the family it groups under. */
function describe(item: ToolItem, workspace?: string): { verb: string; family: string; detail: string; icon: IconName } {
  const a = item.args;
  const str = (k: string) => (typeof a[k] === "string" ? (a[k] as string) : a[k] === undefined ? "" : JSON.stringify(a[k]));
  const base = (p: string) => p.split("/").filter(Boolean).pop() ?? p;
  const r = item.running;
  switch (item.name) {
    case "Exec":
      return { verb: verb("Exec", r), family: "Exec", detail: commandPreview(str("command"), workspace), icon: "terminal" };
    case "Read":
      return { verb: verb("Read", r), family: "Read", detail: base(str("path")), icon: "file" };
    case "Write":
    case "AppendFile":
      // A write the reply cap cut is saved in part by the host, whose result opens with CUT OFF; the step
      // says so, or the turn read as a file written whole followed by an unexplained second write.
      return { verb: cutOff(item) ? t("tool.cut") : verb(item.name, r), family: "Write", detail: base(str("path")), icon: "pen" };
    case "FinalizeFile":
      return { verb: verb("FinalizeFile", r), family: "Write", detail: base(str("path")), icon: "pen" };
    case "Edit":
      return { verb: verb("Edit", r), family: "Edit", detail: base(str("path")), icon: "pen" };
    case "Find":
    case "Search":
      return { verb: verb("Find", r), family: "search", detail: str("pattern") || str("query"), icon: "search" };
    case "WebSearch":
      return { verb: verb("WebSearch", r), family: "search", detail: str("query"), icon: "search" };
    case "WebFetch":
      return { verb: verb("WebFetch", r), family: "WebFetch", detail: str("url").replace(/^https?:\/\//, "").slice(0, 60), icon: "globe" };
    case "SendFile":
      return { verb: verb("SendFile", r), family: "SendFile", detail: base(str("path")), icon: "attach" };
    case "Widget":
      return { verb: verb("Widget", r), family: "Widget", detail: str("title"), icon: "sliders" };
    case "ImageView":
      return { verb: verb("ImageView", r), family: "ImageView", detail: `${base(str("path"))}${str("task") ? " · " + str("task").slice(0, 60) : ""}`, icon: "image" };
    case "DocView":
      return { verb: verb("DocView", r), family: "DocView", detail: `${base(str("path"))}${str("pages") ? " · " + t("tool.DocView.pages", { pages: str("pages") }) : ""}`, icon: "file" };
    case "AttachMedia":
      return { verb: verb("AttachMedia", r), family: "media", detail: `${Array.isArray(a.items) ? a.items.length : 1}`, icon: "image" };
    case "AskUser":
      return { verb: t("tool.AskUser"), family: "AskUser", detail: "", icon: "question" };
    case "Skill":
      return { verb: verb("Skill", r), family: "Skill", detail: str("skill") || str("name"), icon: "skill" };
    case "SettingsGet":
      return { verb: verb("SettingsGet", r), family: "SettingsGet", detail: str("section"), icon: "settings" };
    case "SettingsChange":
      return { verb: verb("SettingsChange", r), family: "SettingsChange", detail: a.changes && typeof a.changes === "object" ? Object.keys(a.changes).join(", ") : "", icon: "settings" };
    case "Remember":
    case "Recall":
    case "Forget":
      return { verb: t(`tool.${item.name}`), family: item.name, detail: str("query") || str("text").slice(0, 60), icon: "bulb" };
    case "NotesList":
    case "NoteRead":
    case "NoteDelete":
      return { verb: verb(item.name, r), family: "notes", detail: str("query") || str("note_id"), icon: "note" };
    case "NoteWrite":
      return { verb: verb(str("note_id") ? "NoteWrite" : "NoteCreate", r), family: "notes", detail: str("title") || str("note_id"), icon: "note" };
    case "NoteAttach":
      return { verb: verb("NoteAttach", r), family: "notes", detail: base(str("path")), icon: "attach" };
    case "Verify":
      return { verb: r ? t("tool.Verify.on") : item.error ? t("tool.Verify.failed") : t("tool.Verify.off"), family: "Verify", detail: str("criterion"), icon: "wrench" };
    case "SubAgent":
      return { verb: verb("SubAgent", r), family: "SubAgent", detail: str("name") || str("task").split("\n")[0].slice(0, 60), icon: "spawn" };
    case "SubAgentList":
      return { verb: t("tool.SubAgentList"), family: "SubAgentList", detail: "", icon: "spawn" };
    case "QuickAgent":
      return { verb: verb("QuickAgent", r), family: "QuickAgent", detail: str("task").split("\n")[0].slice(0, 80), icon: "bolt" };
    case "SubAgentSend":
    case "SubAgentDelete":
      return { verb: verb(item.name, r), family: item.name, detail: str("name"), icon: "spawn" };
    case "ReportToLeader":
      return { verb: verb("ReportToLeader", r), family: "ReportToLeader", detail: str("text").split("\n")[0].slice(0, 80), icon: "spawn" };
    case "SpawnAgent":
      return { verb: verb("SpawnAgent", r), family: "SpawnAgent", detail: str("title"), icon: "spawn" };
    case "SendMessageToThread":
      return { verb: verb(item.name, r), family: item.name, detail: str("session_id"), icon: "send" };
    case "AskPeer":
      return { verb: verb("AskPeer", r), family: "AskPeer", detail: str("name"), icon: "question" };
    case "StaySilent":
      return { verb: t("tool.StaySilent"), family: "StaySilent", detail: str("note").slice(0, 60), icon: "dot" };
    case "SavePrompt":
      return { verb: verb("SavePrompt", r), family: "SavePrompt", detail: str("title"), icon: "wand" };
    case "HistorySearch":
      return { verb: verb("HistorySearch", r), family: "search", detail: str("query"), icon: "search" };
    case "ChatSearch":
      return { verb: verb("ChatSearch", r), family: "search", detail: [str("query"), str("project")].filter(Boolean).join(" · "), icon: "search" };
    case "RecentChats":
      return { verb: verb("RecentChats", r), family: "search", detail: [str("project"), str("after"), str("before")].filter(Boolean).join(" · "), icon: "search" };
    case "ToolSearch": {
      // A search that loaded a group says which, and how many tools came with it; the query is what
      // the model typed, and the group is what the reader wants to know it now has.
      const loaded = item.groups?.length ? item.groups : null;
      const asked = searchedGroup(a);
      if (loaded || asked) {
        const detail = loaded ? loaded.map((g) => groupDetail(g.group, g.tools)).join(", ") : groupName(asked);
        return { verb: t(`tool.grouploaded.${r ? "on" : "off"}`), family: "ToolSearch", detail, icon: "wrench" };
      }
      return { verb: verb("ToolSearch", r), family: "ToolSearch", detail: str("query") || str("select"), icon: "search" };
    }
    // Calls imported from another program that have no native tool of their own: the host keeps
    // them under their own names, and they read as the native step they amount to.
    case "Task":
    case "Agent":
      return { verb: verb("SubAgent", r), family: "SubAgent", detail: str("description") || str("prompt").split("\n")[0].slice(0, 60), icon: "spawn" };
    case "TodoWrite":
    case "todowrite":
    case "update_plan": {
      const list = Array.isArray(a.todos) ? a.todos : Array.isArray(a.plan) ? a.plan : [];
      const finished = list.filter((x) => typeof x === "object" && x && ["completed", "done"].includes(String((x as Record<string, unknown>).status))).length;
      return { verb: t("imp.tool.plan"), family: "plan", detail: t("imp.tool.plan.n", { n: list.length, done: finished }), icon: "check" };
    }
    case "apply_patch": {
      const patch = str("input") || str("patch") || str("raw");
      const files = [...patch.matchAll(/^\*\*\* (?:Update|Add|Delete) File: (.+)$/gm)].map((m) => base(m[1].trim()));
      return { verb: verb("Edit", r), family: "Edit", detail: files.join(", ").slice(0, 60), icon: "pen" };
    }
    case "ComputerUI": {
      // The element and the outcome, read out of the host's answer: "Pressed · button “Send” · confirmed".
      const step = uiStep(a, item.result, item.error);
      const outcome = step.status ? t(`tool.ComputerUI.status.${step.status}`) : step.found !== null ? t("tool.ComputerUI.found", { n: step.found }) : "";
      return { verb: t(`tool.ComputerUI.${step.action}.${r ? "on" : "off"}`), family: "ComputerUI", detail: [step.target, outcome].filter(Boolean).join(" · "), icon: "monitor" };
    }
    case "HistoryExpand":
      return { verb: t("tool.HistoryExpand"), family: "HistoryExpand", detail: t("tool.HistoryExpand.range", { from: str("from_seq"), to: str("to_seq") }), icon: "file" };
    default: {
      if (item.name.startsWith("Board")) {
        const what = item.name.replace(/^Board/, "").toLowerCase();
        const word = what === "add" || what === "update" ? t(`tool.board.${what}.${r ? "on" : "off"}`) : what === "get" ? t("tool.board.get") : t("tool.board.list");
        return { verb: t("tool.board", { what: word }), family: item.name, detail: str("title") || str("task_id") || str("id"), icon: "skill" };
      }
      // The names of the agent's own machinery are the tool ids themselves: they are what the agent
      // writes in its own reasoning and what the documentation calls them, so they stay as they are.
      // The assistant of Atlas is not: its steps read as what it did, in words, and never name the tool.
      if (isAtlasTool(item.name)) return { ...atlasStep(item.name, a, r), icon: "atlas" };
      if (item.name.startsWith("Self")) return { verb: item.name.replace(/^Self/, "Self: "), family: item.name, detail: str("branch") || str("title") || str("repo"), icon: "wrench" };
      if (item.name.startsWith("Schedule")) return { verb: item.name.replace(/^Schedule/, "Schedule: "), family: item.name, detail: str("name") || str("schedule_id"), icon: "clock" };
      if (item.name.startsWith("Service")) {
        const what = item.name.replace(/^Service/, "").toLowerCase();
        const word = what === "start" || what === "stop" ? verb(`Service${what[0].toUpperCase()}${what.slice(1)}`, r) : what === "logs" ? t("tool.ServiceLogs") : t("tool.ServiceList");
        return { verb: word, family: item.name, detail: str("name") ? `${str("name")}${str("command") ? " · " + str("command").slice(0, 50) : ""}` : "", icon: "globe" };
      }
      if (item.name.startsWith("Loop")) return { verb: item.name.replace(/^Loop/, "Loop: "), family: item.name, detail: str("reason") || str("note") || str("instruction").slice(0, 60), icon: "loop" };
      if (item.name.startsWith("Mcp")) {
        // Mcp_Postingboard_read_thread → "postingboard · read thread", with the first string argument as the detail.
        const parts = item.name.replace(/^Mcp_?/, "").split("_");
        const server = (parts.shift() ?? "").toLowerCase();
        const tool = parts.join(" ").replace(/_/g, " ");
        const first = Object.values(a).find((v) => typeof v === "string") as string | undefined;
        return { verb: `${server} · ${tool}`.trim(), family: item.name, detail: (first ?? "").slice(0, 60), icon: "plug" };
      }
      // A wrench, not the dot: at the step list's size the dot read as an icon that failed to load.
      return { verb: item.name, family: item.name, detail: Object.keys(a).length ? JSON.stringify(a).slice(0, 60) : "", icon: "wrench" };
    }
  }
}

function ActivityList({ items, compact, onRetry }: { items: Activity[]; compact: boolean; onRetry?: (seq: number) => void }) {
  const steps = !!useFocusChat()?.orchestrator;
  const { id: sessionId, translateInto } = useContext(SessionContext);
  const out: ReactElement[] = [];
  let i = 0;
  while (i < items.length) {
    const it = items[i];
    if (it.kind === "note") {
      out.push(
        <Translatable key={i} sessionId={sessionId} seq={it.seq} text={it.text} translation={it.translation} live={false} into={translateInto}>
          {(said) => (
            <div className="note">
              <Md className="md" text={said.text} />
              {said.line ?? said.offer}
              {it.seq && onRetry && <MessageActions text={said.text} actions={[{ icon: "reload", label: t("turn.retry"), onSelect: () => onRetry(it.seq!) }]} />}
            </div>
          )}
        </Translatable>,
      );
      i++;
      continue;
    }
    if (it.kind === "thinking") {
      if (!compact) out.push(<ThoughtBlock key={i} text={it.text} />);
      i++;
      continue;
    }
    if (it.kind === "summary") {
      let j = i;
      while (j < items.length && items[j].kind === "summary") j++;
      const group = items.slice(i, j) as SummaryItem[];
      if (group.length > 1) out.push(<SummaryGroup key={i} group={group} />);
      else out.push(<SummaryRow key={i} text={it.text} reason={it.reason} />);
      i = j;
      continue;
    }
    if (it.kind === "group") {
      out.push(<GroupLoadRow key={`g${i}`} group={it.group} tools={it.tools} />);
      i++;
      continue;
    }
    // A question is a step where it was asked, one row each: it used to be drawn after all of the
    // turn's steps, so one asked first sat under the work it started, and two never group into
    // "Asked you 2 times" because each carries its own answer.
    if (it.kind === "tool" && it.name === "AskUser") {
      out.push(<AskUserRecord key={it.id} item={it} />);
      i++;
      continue;
    }
    // The orchestrator's own steps are one row each, named in the project's words: "Task created ·
    // Photos" twice says more than "Called Tasks 2 times".
    if (steps && stepDescription(it)) {
      out.push(<ToolRow key={it.id} item={it} />);
      i++;
      continue;
    }
    // Group consecutive tools of one family (Read/Read/Read → "Read 3 files").
    const family = it.name;
    let j = i;
    while (j < items.length && items[j].kind === "tool" && (items[j] as ToolItem).name === family) j++;
    const group = items.slice(i, j) as ToolItem[];
    if (group.length > 1) out.push(<ToolGroup key={i} family={family} group={group} />);
    else out.push(<ToolRow key={it.id} item={it} />);
    i = j;
  }
  return <>{out}</>;
}

/** "Loaded tool group: Browser (12 tools)" — a group the run loaded by calling one of its tools by name. */
function GroupLoadRow({ group, tools }: { group: string; tools: number }) {
  return (
    <div className="act-wrap">
      <div className="act grouploaded">
        <Icon name="wrench" size={16} />
        <span className="verb">{t("tool.grouploaded.off")}</span>
        <span className="detail">{groupDetail(group, tools)}</span>
      </div>
    </div>
  );
}

function ToolGroup({ family, group }: { family: string; group: ToolItem[] }) {
  const running = group.some((g) => g.running);
  const [open, setOpen] = useState(running);
  useEffect(() => {
    if (running) setOpen(true);
  }, [running]);
  const d = describe(group[group.length - 1]);
  // "Edited 2 files +31 −4": what the group changed, counted when every call in it can be.
  const lines = WRITERS_COUNTED.includes(family) && !running ? sumLines(group.filter((g) => !g.error).map((g) => lineChange(g.name, g.args, g.result ?? ""))) : null;
  return (
    <div className="group">
      <div className={`act head ${running ? "running" : ""}`} onClick={() => setOpen((o) => !o)}>
        <Icon name={d.icon} />
        <span className="verb">{groupVerb(d.family, running, group.length, family)}</span>
        <LineFigures lines={lines} />
        {group.some(cutOff) && <span className="act-cut" data-cut>{t("tool.cut")}</span>}
        <span className="act-end"><Chevron open={open} /></span>
      </div>
      {open && group.map((g) => <ToolRow key={g.id} item={g} nested />)}
    </div>
  );
}

/** "Read 3 files", "Прочитал 3 файла" — the whole line, because the count sits inside it. */
const GROUPED = ["Exec", "Read", "Write", "Edit", "search", "WebFetch", "SendFile", "media"];

function groupVerb(family: string, running: boolean, n: number, name: string): string {
  if (family.startsWith("atlas.")) return atlasGroup(family, n, running);
  if (!GROUPED.includes(family)) return plural(`tool.group.other${running ? "" : ".done"}`, n, { name });
  return plural(`tool.group.${family}${running ? "" : ".done"}`, n);
}

function SummaryGroup({ group }: { group: SummaryItem[] }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="act-wrap">
      <div className="act prose" onClick={() => setOpen((o) => !o)}>
        <Icon name="compact" />
        <span className="verb">{t("session.compacted.title")}</span>
        <span className="detail">{t("session.compacted.group", { n: group.length })}</span>
        <span className="act-end"><Chevron open={open} /></span>
      </div>
      {open && group.map((s, k) => <SummaryRow key={k} text={s.text} reason={s.reason} />)}
    </div>
  );
}

function SummaryRow({ text, reason }: { text: string; reason: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="act-wrap">
      <div className="act prose" onClick={() => setOpen((o) => !o)}>
        <Icon name="compact" />
        <span className="verb">{t("session.compacted.title")}</span>
        <span className="detail">{reason !== "auto" ? `${reason} · ` : ""}{plainPreview(text, 100)}</span>
        <span className="act-end"><Chevron open={open} /></span>
      </div>
      {open && <Md className="summary-inline" text={text} />}
    </div>
  );
}

function ThoughtBlock({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="act-wrap">
      <div className="act prose" onClick={() => setOpen((o) => !o)}>
        <Icon name="bulb" />
        <span className="verb">{t("session.reasoning")}</span>
        <span className="detail">{plainPreview(text, 100)}</span>
        <span className="act-end"><Chevron open={open} /></span>
      </div>
      {open && <div className="thought">{text}</div>}
    </div>
  );
}

/** The steps whose arguments carry the text they wrote, so their lines can be counted. */
const WRITERS_COUNTED = ["Write", "AppendFile", "Edit", "MultiEdit"];

/** The tools whose detail is a file the panel can open. */
const FILE_TOOLS = ["Read", "Write", "AppendFile", "FinalizeFile", "Edit", "ImageView", "DocView", "SendFile"];

/** The steps that name one subagent, and so offer to open it beside the leader. */
const SUBAGENT_STEPS = ["SubAgent", "SubAgentSend"];

/** Which subagent a step names: the session the host's answer reports, else the name in the call. */
function subagentOfStep(item: ToolItem): { id?: string; name?: string } | null {
  const id = /\(session ([\w-]+)\)/.exec(item.result ?? "")?.[1];
  const name = typeof item.args.name === "string" && item.args.name.trim() ? item.args.name.trim() : undefined;
  return id || name ? { id, name } : null;
}

/** The model a QuickAgent call ran on: what its answer names, else what the call asked for. */
export function quickModelOf(item: Pick<ToolItem, "args" | "result">): string {
  const named = /^\[quick agent on (\S+) \(session /.exec(item.result ?? "")?.[1];
  return named ?? (typeof item.args.model === "string" ? item.args.model : "");
}

/** The helper session a QuickAgent call started: named in its answer once it has one. */
export function quickSessionOf(result: string | undefined): string | null {
  return /^\[quick agent on \S+ \(session ([\w-]+)\)/.exec(result ?? "")?.[1] ?? null;
}

/** How often a running QuickAgent call looks for the session it started, until it finds it. */
const QUICK_FIND_MS = 1500;

/** The session behind a QuickAgent call: from its answer, or while it runs from the leader's list of
 *  quick agents, matched by the call's id. A list it may not read (a shared link) ends the looking. */
function useQuickSession(leaderId: string, item: ToolItem): string | null {
  const named = quickSessionOf(item.result);
  const [found, setFound] = useState<string | null>(null);
  useEffect(() => {
    if (named || !leaderId || !item.running) return;
    let gone = false;
    let timer: number | undefined;
    const look = () => {
      api.get<{ quick_agents?: QuickAgentRow[] }>(`/api/sessions/${encodeURIComponent(leaderId)}/quick-agents`)
        .then((r) => {
          if (gone) return;
          const row = (r?.quick_agents ?? []).find((q) => q.call === item.id);
          if (row) setFound(row.session_id);
          else timer = window.setTimeout(look, QUICK_FIND_MS);
        })
        .catch(() => undefined);
    };
    look();
    return () => { gone = true; if (timer) window.clearTimeout(timer); };
  }, [named, leaderId, item.id, item.running]);
  return named ?? found;
}

/** How often a running QuickAgent call asks whether its helper waits for the operator. The helper's own
 *  steps stream; whether its browser request is open is a row of the leader's list, read again. */
const QUICK_WAIT_MS = 2000;

/** What the helper of a running QuickAgent call waits for the operator to do, or null. */
function useQuickWait(leaderId: string, item: ToolItem, child: string | null): QuickWait | null {
  const [wait, setWait] = useState<QuickWait | null>(null);
  useEffect(() => {
    if (!leaderId || !child || !item.running) { setWait(null); return; }
    let gone = false;
    let timer: number | undefined;
    const look = () => {
      api.get<{ quick_agents?: QuickAgentRow[] }>(`/api/sessions/${encodeURIComponent(leaderId)}/quick-agents`)
        .then((r) => { if (!gone) setWait((r?.quick_agents ?? []).find((q) => q.session_id === child)?.waiting ?? null); })
        .catch(() => undefined)
        .finally(() => { if (!gone) timer = window.setTimeout(look, QUICK_WAIT_MS); });
    };
    look();
    return () => { gone = true; if (timer) window.clearTimeout(timer); };
  }, [leaderId, child, item.running]);
  return wait;
}

/** The minutes and seconds left of a wait, ticking once a second. */
function useLeft(until: string): number {
  const end = Date.parse(until);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  return Number.isNaN(end) ? 0 : Math.max(0, end - now);
}

/** The helper waits, inside the leader's call, for what only the operator can do in the browser: said
 *  under the call with what to do and how long it waits, and the way to it. The hand-over and the
 *  sign-in form are the conversation's own browser's, opened from here; the move into their Chrome is
 *  answered on the request card below the conversation, so it names that instead of opening anything. */
function QuickWaitRow({ wait }: { wait: QuickWait }) {
  const { openBrowser, toast } = useContext(SessionContext);
  const left = useLeft(wait.until);
  const [declining, setDeclining] = useState(false);
  const chrome = wait.kind === "chrome";
  const login = wait.kind === "login";
  const title = chrome ? t("qagent.wait.chrome") : login ? t("qagent.wait.login") : t("qagent.wait.title");
  const what = needWords({ reason: wait.kind, what: wait.what });
  const decline = () => {
    setDeclining(true);
    api.post(`/api/browsers/${encodeURIComponent(wait.group_id)}/decline`, {})
      .catch((e: unknown) => toast(e instanceof Error ? e.message : String(e)))
      .finally(() => setDeclining(false));
  };
  return (
    <div className="quick-wait" role="status" data-quick-wait={wait.kind}>
      <Icon name={login ? "lock" : "globe"} size={16} />
      <span className="quick-wait-main">
        <span className="quick-wait-t">{title}</span>
        <span className="quick-wait-m">{what}</span>
        <span className="quick-wait-left num">{chrome ? t("qagent.wait.left.chrome", { time: duration(left) }) : t("qagent.wait.left", { time: duration(left) })}</span>
      </span>
      {!chrome && openBrowser && <button type="button" className="btn small primary" onClick={openBrowser}>{login ? t("qagent.wait.form") : t("qagent.wait.open")}</button>}
      {!chrome && !login && wait.group_id && <button type="button" className="btn small ghost" disabled={declining} onClick={decline}>{t("qagent.wait.decline")}</button>}
    </div>
  );
}

/** A quick agent's work under the call that ran it: its own conversation, steps open, following it live.
 *  Before its session is known, and for a call whose helper is gone, the call and its answer as any step. */
function QuickAgentSteps({ item }: { item: ToolItem }) {
  const { id: leaderId, preview, toast } = useContext(SessionContext);
  const child = useQuickSession(leaderId, item);
  const wait = useQuickWait(leaderId, item, child);
  if (!child) return item.running ? <div className="quick-agent pending sub faint">{t("qagent.starting")}</div> : <ToolCard item={item} />;
  return (
    <div className="quick-agent" data-quick-agent={child}>
      <SubagentTranscript id={child} onPreview={preview} toast={toast} inline fallback={<ToolCard item={item} />} />
      {wait && <QuickWaitRow wait={wait} />}
    </div>
  );
}

/** An AskUser call's record among the turn's steps. The call the session still waits on is a step
 *  that says so; the card that answers it is above the composer. */
function AskUserRecord({ item }: { item: ToolItem }) {
  const { id: sessionId, asking, preview } = useContext(SessionContext);
  const [open, setOpen] = useDisclosed(`${sessionId}:tool:${item.id}`, false);
  const asked = Array.isArray(item.args.questions) ? (item.args.questions as Question[]) : [];
  const waiting = item.result === undefined && asking !== "" && asking === questionsKey(asked);
  return <AskRecord item={item} waiting={waiting} open={open} onToggle={() => setOpen((o) => !o)} sessionId={sessionId} onOpen={preview} />;
}

function ToolRow({ item, nested }: { item: ToolItem; nested?: boolean }) {
  const { id: sessionId, workspace, folders, preview, openJobs, native } = useContext(SessionContext);
  const [open, setOpen] = useDisclosed(`${sessionId}:tool:${item.id}`, false);
  const openSubagent = useContext(SubagentOpener);
  const subagentRef = SUBAGENT_STEPS.includes(item.name) ? subagentOfStep(item) : null;
  const step = useFocusChat()?.orchestrator ? stepDescription(item) : null;
  const d = step ?? describe(item, workspace);
  const job = execJob(item);
  const quick = item.name === "QuickAgent";
  // A quick agent's steps are drawn under its call while it works and fold away once it has answered,
  // like the command a running Exec shows; opened again they are there to read.
  const expanded = open || (item.running && (item.name === "Exec" || quick));
  // The file a step names is the evidence: it opens where the answer's citations open.
  const path = FILE_TOOLS.includes(item.name) ? toolSource(item, sessionId, workspace, folders) : null;
  const openFile = (e: React.MouseEvent) => {
    if (!path) return;
    e.stopPropagation();
    preview(path);
  };
  return (
    <div className={`act-wrap ${nested ? "nested" : ""}`}>
      <div className={`act ${step ? "step" : ""} ${item.error ? "error" : ""} ${item.running ? "running" : ""}`} data-cut={cutOff(item) || undefined} onClick={() => setOpen((o) => !o)} role="button" aria-expanded={expanded} tabIndex={0} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setOpen((o) => !o); } }}>
        <Icon name={d.icon} size={16} />
        <span className="verb">{d.verb}</span>
        {d.detail && (path ? (
          <button type="button" className="detail link" onClick={openFile} title={t("turn.open.file", { name: d.detail })}>{d.detail}</button>
        ) : (
          <span className="detail">{d.detail}</span>
        ))}
        <span className="act-end">
          {WRITERS_COUNTED.includes(item.name) && !item.running && !item.error && <LineFigures lines={lineChange(item.name, item.args, item.result ?? "")} />}
          {/* A step imported from another program keeps the name it had there, beside Daedalus's own verb. */}
          {item.orig && item.orig !== d.verb && <span className="act-orig" title={t("imp.tool.orig", { name: item.orig })}>{item.orig}</span>}
          {item.cli && <CliBadge vendor={native ?? null} />}
          {item.error && !item.running && <span className="failed">{t("turn.failed")}</span>}
          {item.name === "Verify" && !item.running && (
            <button type="button" className="receipt-link" onClick={(e) => { e.stopPropagation(); openJobs(); }}>{t("turn.receipt")}</button>
          )}
          {job && (
            <button type="button" className="receipt-link exec-job" title={job.moved ? `${t("turn.exec.moved.hint")} · ${job.id}` : job.id} onClick={(e) => { e.stopPropagation(); openJobs(); }}>
              <span className="exec-job-long">{t(job.moved ? "turn.exec.moved" : "turn.exec.background")} · {job.id}</span>
              <span className="exec-job-short">{t("turn.exec.background")}</span>
            </button>
          )}
          {openSubagent && subagentRef && (
            <button type="button" className="receipt-link subagent-link" onClick={(e) => { e.stopPropagation(); openSubagent(subagentRef); }}>{t("subagents.open.one")}</button>
          )}
          {quick && quickModelOf(item) && <span className="act-orig quick-model">{quickModelOf(item)}</span>}
          {item.ms !== undefined && item.ms >= 500 && <span className="dur num">{duration(item.ms)}</span>}
          <Chevron open={expanded} />
        </span>
      </div>
      {/* A picture shown to the model comes back with the result and is drawn from there, as the model
          saw it (cropped, scaled); the file itself is drawn only for one a vision model described. */}
      {item.name === "ImageView" && !item.running && !item.images?.length && <ToolAttachment item={item} />}
      {item.name === "DocView" && !item.running && <ToolAttachment item={item} />}
      {!!item.images?.length && !item.running && <ToolImages item={item} />}
      {expanded && (quick ? <QuickAgentSteps item={item} /> : <ToolCard item={item} />)}
    </div>
  );
}

function ToolCard({ item }: { item: ToolItem }) {
  const a = item.args;
  const parts: ReactNode[] = [];
  if (item.diff) parts.push(<div key="c" className="approval-diff"><DiffView text={item.diff} /></div>);
  else if (item.name === "Exec") parts.push(<RawHtml key="c" html={codeBlock(String(a.command ?? ""), "bash")} />);
  else if (item.name === "Write") parts.push(<RawHtml key="c" html={codeBlock(String(a.content ?? "").slice(0, 4000), langOf(String(a.path ?? "")))} />);
  else if (item.name === "Edit") {
    // An Edit carries one replacement or a batch of them (edits=[…]); both are drawn as one diff.
    const pairs = Array.isArray(a.edits)
      ? (a.edits as Record<string, unknown>[]).map((e) => [String(e?.old_string ?? ""), String(e?.new_string ?? "")])
      : [[String(a.old_string ?? a.old ?? ""), String(a.new_string ?? a.new ?? "")]];
    const before = pairs.map(([old]) => old).join("\n…\n");
    const after = pairs.map(([, now]) => now).join("\n…\n");
    const patch = pairs.flatMap(([old, now]) => [...old.split("\n").map((l) => `-${l}`), ...now.split("\n").map((l) => `+${l}`)]).join("\n");
    // The same head as the written file and the command beside it — a label and a copy button —
    // so the three expanded steps read as one kind of block; the copy takes the change as a patch.
    parts.push(
      <div key="c" className="codecard diffcard">
        <div className="codehead">
          <span>diff</span>
          <button className="copy" data-copy="1" data-copy-text={patch} type="button" aria-label={t("common.copy")} title={t("common.copy")}>
            <span className="glyph-copy"><Icon name="copy" size={14} /></span>
            <span className="glyph-done"><Icon name="check" size={14} /></span>
          </button>
        </div>
        <div className="diff">
          <pre className="del">{before}</pre>
          <pre className="add">{after}</pre>
        </div>
      </div>,
    );
  }
  else parts.push(<RawHtml key="c" html={codeBlock(JSON.stringify(a, null, 2), "args")} />);
  if (item.result !== undefined) parts.push(<ToolResultText key="r" item={item} />);
  return <div className="toolcard">{parts}</div>;
}

type Verification = { id: number; criterion: string; command: string; exit_code: number; passed: number; output_head: string; duration_ms: number; at: string; sandboxed: number; dependencies: string; tests_run: number | null };

/** A cited Verify receipt: what was claimed, the command that checked it, and how it ended. */
function ReceiptDialog({ sessionId, receipt, onClose }: { sessionId: string; receipt: string; onClose: () => void }) {
  const [row, setRow] = useState<Verification | null | undefined>(undefined);
  useEffect(() => {
    let gone = false;
    api
      .get<Verification[]>(`/api/sessions/${sessionId}/verifications`)
      .then((rows) => !gone && setRow(rows.find((r) => `v${r.id}` === receipt) ?? null))
      .catch(() => !gone && setRow(null));
    return () => {
      gone = true;
    };
  }, [sessionId, receipt]);
  // The shared sheet: its own title, close button, Escape and focus return, where a hand-built backdrop
  // and box had only a click outside.
  return (
    <Sheet title={t("session.receipt", { id: receipt })} onClose={onClose} size="md" className="receipt-sheet">
      {row === undefined && <div className="empty">{t("common.loading")}</div>}
      {row === null && <div className="empty">{t("session.receipt.none", { id: receipt })}</div>}
      {row && (
        <>
          <p className={`receipt-claim ${row.passed ? "ok" : "bad"}`}>
            <Icon name={row.passed ? "check" : "alert"} size={16} />
            <span><b>{row.passed ? t("session.receipt.ok") : t("session.receipt.fail")}</b> — {row.criterion}</span>
          </p>
          <div className="sub">
            {t("session.receipt.meta", { code: row.exit_code, secs: (row.duration_ms / 1000).toFixed(1), when: timeAgo(row.at) })}
            {row.tests_run !== null && t("session.receipt.tests", { n: row.tests_run })}
            {row.sandboxed ? t("session.receipt.sandboxed") : ""}
            {row.dependencies && t("session.receipt.depends", { list: row.dependencies })}
          </div>
          <RawHtml html={codeBlock(row.command, "sh")} />
          {row.output_head && (looksLikeDiff(row.output_head) ? <DiffView text={row.output_head} /> : <pre className="filetext">{row.output_head}</pre>)}
        </>
      )}
    </Sheet>
  );
}

/** `link` is the address this chat lives at, which a link to one of its messages starts from. */
const NO_FOLDERS: SessionFolder[] = [];
const NO_COMMANDS: SlashCommand[] = [];

/** `asking`: the key of the questions the session waits on (empty: none), so the transcript's AskUser
 *  call that asked them reads as waiting and an older unanswered one does not. */
/** `compose`: put text into the conversation's composer for the operator to send (a widget's ask);
 *  absent where the transcript has no composer of its own. */
/** `openBrowser`: open the conversation's Browser tab, where a quick agent's hand-over or sign-in form is
 *  answered; absent where the transcript is not the conversation's own screen. */
const SessionContext = createContext<{ id: string; workspace: string; folders: SessionFolder[]; preview: (src: PreviewSource) => void; openJobs: () => void; toast: (text: string) => void; link: string; asking: string; compose?: (text: string) => boolean; openSources?: (turnKey: string) => void; reveal?: (reply: SentReply) => void; openBrowser?: () => void;
  /** The operator's language, which "Translate" under the agent's texts asks for; only the conversation's own view offers it. */
  translateInto?: string;
  /** The vendor whose own client runs the chat, when it is a native one. */
  native?: NativeVendor | null }>({
  id: "",
  workspace: "",
  folders: NO_FOLDERS,
  preview: () => undefined,
  openJobs: () => undefined,
  toast: () => undefined,
  link: "",
  asking: "",
});

/** Opens one of the session's subagents beside it, by id or by the name its leader gave it; null opens
 *  the list. Absent (null) where the transcript is not a leader's own screen. */
const SubagentOpener = createContext<((ref: { id?: string; name?: string } | null) => void) | null>(null);

/** Whether the steps of a turn are drawn open and stay open when the run ends: a helper's conversation
 *  beside its leader is read for what it did, where the leader's own chat folds the work away. */
const StepsOpen = createContext(false);

/** The refused call the operator's decision is awaited on (empty: none). The block of steps that holds
 *  it opens and says so until the decision: the dock above the composer is the place to answer, and a
 *  folded "Worked for 1m 42s" over the refusal read as a finished turn whose "press Allow" had no button. */
const AwaitingCall = createContext("");

const NO_SPEEDS: Record<string, RunSpeed> = {};
/** Each run's generation speed by run id, read by the label under a turn's answer and by nothing else, so
 *  a speed that arrives re-renders those labels and not the turns around them, which are memoised. */
const RunSpeeds = createContext<Record<string, RunSpeed>>(NO_SPEEDS);

/** "≈ 87 tok/s" in the row under a finished turn's answer, with its output, generation time and model on
 *  hover; nothing for a run the host has no speed for. */
function TurnSpeed({ runId }: { runId?: string }) {
  const speed = useContext(RunSpeeds)[runId ?? ""];
  if (!speed) return null;
  const { label, title } = speedWords(speed);
  return <span className="msg-speed" title={title} aria-label={title} data-speed>{label}</span>;
}

/** A tool's path as the workspace knows it: absolute paths inside the workspace become relative, others stay unreachable. */
function workspaceRelative(path: string, workspace: string): string | null {
  if (!path) return null;
  if (!path.startsWith("/")) return path.replace(/^\.\//, "");
  const root = workspace.replace(/\/+$/, "");
  if (root && (path === root || path.startsWith(root + "/"))) return path.slice(root.length + 1);
  return null;
}

/** The file an ImageView or a DocView opened: a picture under the step, a document as a tile with the
 *  pages read; either opens in the centred viewer. */
function ToolAttachment({ item }: { item: ToolItem }) {
  const { id, workspace, folders, preview } = useContext(SessionContext);
  const src = id ? toolSource(item, id, workspace, folders) : null;
  if (!src) return null;
  const name = src.path.split("/").pop() ?? src.path;
  if (previewKind(name) === "image") {
    return (
      <div className="tool-attachment">
        <AuthImg src={src} alt={name} className="tool-image" onClick={() => preview(src)} />
      </div>
    );
  }
  // A document read by pages names the pages beside its name, so the tile says what was read of it.
  const pages = typeof item.args.pages === "string" && item.args.pages ? item.args.pages : "";
  return (
    <div className="tool-attachment">
      <button type="button" className="file-chip" data-doc-pages={pages || undefined} onClick={() => preview(src)} title={t(canPreview(name) ? "preview.open" : "preview.download")}>
        <span aria-hidden>{fileGlyph(name)}</span> {name}{pages && <span className="faint"> · {t("tool.DocView.pages", { pages })}</span>}
      </button>
    </div>
  );
}

/** The pictures a tool returned with its result (an MCP server's screenshot), under the step the way
 *  ImageView's picture is, each opening in the centred viewer. */
function ToolImages({ item }: { item: ToolItem }) {
  const { id, preview } = useContext(SessionContext);
  if (!id) return null;
  return (
    <div className="tool-attachment tool-images" data-tool-images={item.images?.length ?? 0}>
      {(item.images ?? []).map((image, index) => {
        const src = toolImageSource(id, item.id, index, image.mime_type);
        const name = image.uri || t("turn.tool.image", { n: index + 1 });
        return <AuthImg key={index} src={src} alt={name} className="tool-image" onClick={() => preview(src)} />;
      })}
    </div>
  );
}

/** Where a compaction stands, in words: writing, merging, which part of how many, or summarising. */
function compactionStage(c: Compacting): string {
  return c.stage === "writing"
    ? t("session.compacting.writing")
    : c.stage === "merging"
      ? t("session.compacting.merging")
      : c.parts_total > 1
        ? t("session.compacting.part", { n: Math.min(c.parts_done + 1, c.parts_total), total: c.parts_total })
        : t("session.compacting.summarising");
}

/** The summary written ahead of the trigger, as a quiet note beside the session's own state. */
function AheadStatus({ c }: { c: Compacting }) {
  return <span className="head-status compaction-ahead" role="status" title={t("session.compacting.ahead.hint")}>{t("session.compacting.ahead", { what: compactionStage(c) })}</span>;
}

/** The compaction in flight: which stage, how many parts are summarised, how long it has run. */
function CompactionBar({ c }: { c: Compacting }) {
  useClock(1000);
  const what = compactionStage(c);
  return (
    <div className="livebar head-status compacting" role="status" aria-live="polite">
      <Dot status="compacting" />
      <b>{t("session.compacting.bar")}</b>
      <span className="num">{duration(Date.now() - new Date(c.started_at).getTime())}</span>
      <span className="truncate">{t("session.compacting.messages", { n: c.messages, what })}</span>
    </div>
  );
}

function ToolResultText({ item }: { item: ToolItem }) {
  const { id: sessionId, toast } = useContext(SessionContext);
  const key = `${sessionId}:result:${item.id}`;
  return <ToolResultView sessionId={sessionId} item={item} toast={toast} initial={disclosed.get(key)?.full ?? null} keep={(full) => remember(key, { full })} />;
}

function langOf(path: string): string {
  const ext = path.split(".").pop()?.toLowerCase() ?? "";
  const map: Record<string, string> = { py: "python", ts: "typescript", tsx: "tsx", js: "javascript", md: "markdown", sh: "bash", json: "json", toml: "toml", yaml: "yaml", yml: "yaml", html: "html", css: "css" };
  return map[ext] ?? ext;
}

// ── files ─────────────────────────────────────────────────────────────────

/** A file tree under an API root: a session's workspace or a named workspace; uploads go to ``uploadUrl`` when given. */
export function Files({ base, uploadUrl, onPreview, toast }: { base: string; uploadUrl?: string; onPreview: (src: PreviewSource) => void; toast?: (t: string) => void }) {
  const [path, setPath] = useState("");
  const [data, setData] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  const [showHidden, setShowHidden] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [gen, setGen] = useState(0);
  const upload = useRef<HTMLInputElement>(null);
  useEffect(() => {
    setError(null);
    api
      .get(`${base}/files?path=${encodeURIComponent(path)}`)
      .then(setData)
      .catch((e) => {
        setData(null);
        setError(errorText(e));
      });
  }, [base, path, gen]);
  async function sendFiles(files: FileList | null) {
    if (!files?.length || !uploadUrl) return;
    setUploading(true);
    try {
      const form = new FormData();
      form.append("path", data?.kind === "dir" ? path : path.split("/").slice(0, -1).join("/"));
      for (const f of Array.from(files)) form.append("files", f, f.name);
      const res = await fetch(uploadUrl, { method: "POST", headers: api.authHeaders(), body: form });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail ?? res.statusText);
      setGen((g) => g + 1);
    } catch (e) {
      toast?.(errorText(e));
    } finally {
      setUploading(false);
      if (upload.current) upload.current.value = "";
    }
  }
  if (error) return <div className="empty">{t("session.files.error", { what: path || t("session.files.theworkspace"), error })}</div>;
  if (!data) return <div className="empty">{t("common.loading")}</div>;
  const crumbs = path ? path.split("/") : [];
  const all: any[] = data.kind === "dir" ? data.entries : [];
  const entries = all.filter((e) => showHidden || !e.name.startsWith("."));
  const hidden = all.length - all.filter((e) => !e.name.startsWith(".")).length;
  const download = downloadHref(base, path);
  return (
    <div className="files">
      <div className="crumbs">
        <button className="crumb" onClick={() => setPath("")}>{t("session.files.crumb")}</button>
        {crumbs.map((c, i) => (
          <span key={i}>
            <span className="sub"> / </span>
            <button className="crumb" onClick={() => setPath(crumbs.slice(0, i + 1).join("/"))}>{c}</button>
          </span>
        ))}
        {data.kind !== "dir" && (
          <a className="btn small" style={{ marginLeft: "auto" }} href={download} target="_blank" rel="noreferrer">
            {t("preview.download")}{data.size ? ` · ${fmtBytes(data.size)}` : ""}
          </a>
        )}
        {data.kind === "dir" && uploadUrl && (
          <>
            <input ref={upload} type="file" multiple hidden onChange={(e) => sendFiles(e.target.files)} />
            <button className="btn small" style={{ marginLeft: "auto" }} disabled={uploading} onClick={() => upload.current?.click()} title={t("session.files.upload.title")}>
              <Icon name="up" size={14} /> {t(uploading ? "session.files.uploading" : "session.files.upload")}
            </button>
          </>
        )}
      </div>
      {data.kind === "dir" && entries.length === 0 && <div className="empty">{t("session.files.empty")}</div>}
      {data.kind === "dir" &&
        entries.map((e: any) => (
          <button
            key={e.name}
            className="card pressable row filerow"
            onClick={() => {
              const next = path ? `${path}/${e.name}` : e.name;
              // Files with a preview open in the dialog; folders and the rest are walked into as before.
              if (!e.dir && canPreview(e.name)) onPreview({ base, path: next });
              else setPath(next);
            }}
          >
            <span aria-hidden>{fileGlyph(e.name, e.dir)}</span>
            <div className="grow title">{e.name}</div>
            {!e.dir && <span className="sub">{fmtBytes(e.size)}</span>}
            {e.mtime && <span className="sub">{shortDateTime(e.mtime * 1000)}</span>}
          </button>
        ))}
      {data.kind === "dir" && hidden > 0 && (
        <button className="btn small" onClick={() => setShowHidden((h) => !h)}>
          {plural(showHidden ? "session.files.hidden.hide" : "session.files.hidden", hidden)}
        </button>
      )}
      {data.kind === "file" && data.truncated && <div className="sub" style={{ margin: "6px 0" }}>{t("session.files.truncated")}</div>}
      {data.kind !== "dir" && canPreview(path) && (
        <button className="btn small" style={{ marginBottom: 8 }} onClick={() => onPreview({ base, path })}><Icon name="eye" size={14} /> {t("preview.open")}</button>
      )}
      {data.kind === "file" && <pre className="filetext">{data.content}</pre>}
      {data.kind === "binary" && previewKind(path) === "image" && <AuthImg className="preview" src={{ base, path }} alt={path} onClick={() => onPreview({ base, path })} />}
      {data.kind === "binary" && previewKind(path) !== "image" && <div className="empty">{t("session.files.binary", { size: fmtBytes(data.size) })}</div>}
    </div>
  );
}
