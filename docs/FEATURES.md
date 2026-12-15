# What you get

Most agent products are a chat box in someone else's cloud. Daedalus is the opposite: **one operator, one installation, everything inside it** — a shell, a browser, git, a filesystem, long-running services on ports you can open, a scheduler, subagents, memory — in an app window on your own machine, in a browser on your phone, and in the Telegram app you already have open if you want it there.

Where "inside it" is is your choice, and it is one download either way: a process on your machine in a folder it owns, a container from one published image, or a server you install it on.

It is built to run for weeks: sessions survive restarts, runs resume from snapshots, context is compacted instead of lost, spend is capped by a supervisor the agent cannot edit, and the agent's own improvements land as pull requests, not as silent edits.

<table>
<tr>
<td width="33%" valign="top">

**💬 Telegram-native**<br/>
Every session has its own workspace and speaks in the chat under its own name — in the private chat alone, or in a forum topic each when you bind a group. Files in, files out, voice notes transcribed, questions as inline buttons, answers as rich messages that stream while they are written.

</td>
<td width="33%" valign="top">

**🖥️ A real web app**<br/>
Every screen is an address under `/app`: agents, live transcripts, the files an agent sends you attached under its answer, a file browser with previews (images, Markdown, CSV, PDF, Word, Excel), the files and receipts an answer cites as chips that open the file at the lines it named, up to six sessions side by side (drag a chat or a helper from the sidebar onto the conversation and a snap preview shows where it lands), drag-and-drop and clipboard attachments, a microphone. Beside a chat, a side panel opens on an Overview of it (its state and model, what it changed, its board, its helpers, its context and spend), each a tab of its own, and Files shows the folder's real path. A sidebar with pinned destinations, a More launcher and a ⌘K palette on a desk, a drawer on a phone; Settings is a page of its own, its sections in seven groups beside it, and its search shows the rows themselves. Installable as a PWA.

</td>
<td width="33%" valign="top">

**🛠️ Real tools**<br/>
Shell, files, search, web fetch and search (keyless out of the box, self-hosted SearXNG from Settings → Components, or behind a profile), images shown to the working model or described by a vision model, PDFs read by pages, verification runs, MCP servers per session, skills the agent loads on demand.

</td>
</tr>
<tr>
<td valign="top">

**🔁 Autonomy that stays on a leash**<br/>
Loop agents wake up on an interval or when they say so; cron tasks run in fresh or standing sessions; a heartbeat checks in; every agent keeps its own task board and an inbox keeps you informed. Every run is bounded by the spend and time limits you set, and by a cap on model calls if you set one; a provider outage pauses the work instead of ending it.

</td>
<td valign="top">

**🧬 Self-development**<br/>
The agent edits its own code — this repository — in a git worktree, opens a PR, you approve or reject with a reason in the chat; the agent core it runs on is a fixed, compiled dependency it does not edit. The supervisor pulls, runs preflight and restarts — and rolls back a bad build on its own. On an installation with no GitHub token the same editing stays local; on one that should not change itself at all, the whole subsystem is absent.

</td>
<td valign="top">

**🔐 Keys it never sees**<br/>
Provider keys live in a key proxy — a second container in Docker mode, a second process on `127.0.0.1` natively — that injects them into upstream calls and stops paying once the daily budget is spent. The agent's own process never holds one. Your ChatGPT, Claude Code and SuperGrok logins work as providers too, with their quota windows on screen. A password of your own — a router's, a service's — goes in through the composer's + → Secret (or `/secret` in Telegram): stored encrypted, the agent knows it only as `«secret:name»`, types it into a page, passes it to an MCP tool or reads it in a command as `$DAEDALUS_SECRET_NAME`, and everything that prints it comes back as the placeholder.

</td>
</tr>
<tr>
<td valign="top">

**🫧 Companion**<br/>
Your standing personal agent, by text and by voice: it answers out loud on a call, hands anything substantial to agent sessions, owns goals it checks on a cadence, and reports to your Inbox when you are away. See [The companion](COMPANION.md).

</td>
<td valign="top">

**📁 Projects**<br/>
Add a folder of your own — a repository, a directory of documents — and the agents you start in it work there. Every path they resolve is checked against that folder and one that leads out is refused, not followed: the file tools, the file browser, the preview, the download and the files they send you. `Exec` runs in the folder and is bounded by the sandbox where one is on and by the policy rules where it is not. Several agents share one project and see the same files; an agent started without one still gets a scratch directory of its own, as before. One folder may belong to several projects — it is one place on disk, and each project's rules bind its own agents — but folders never nest: a folder inside another project's, or around it, is refused. When an orchestrator asks for a folder, the request is a card in its chat; an approval that cannot be carried out says why there and in a notification.

</td>
<td valign="top">

**🖥️ An app, not a deployment**<br/>
One download opens a window of its own on macOS, Linux and Windows — the system's web view, or a browser window with nothing around it, decided at run time and never a hard failure. Native mode needs no Docker at all: about 100 MB into a folder the launcher owns, and four seconds from launch to the app.

</td>
</tr>
<tr>
<td valign="top">

**🧾 Evidence you can open**<br/>
An answer that cites a file or a check carries it as a chip: click it and the file opens at the lines it named. `Verify` records a receipt against a criterion, and a change to the agent's own code cannot be applied without one that covers the bytes in it.

</td>
<td valign="top">

**📦 A context that stays bounded**<br/>
A single tool result is clipped to a limit you set; the twenty results already behind it are trimmed to their heads as the turn moves past them, in batches, so the request stops growing without the transcript losing anything. The stored history keeps every result whole — only the copy sent to the model is cut.

</td>
<td valign="top">

**🧩 An installation that says what it is**<br/>
`GET /api/capabilities` answers what *this* install can do — which self-development mode it resolved and why, whether a change is waiting for a restart — and the app, the prompt, the tool registry and the doctor all read that one answer. A tool the installation cannot honour is not registered at all, so the model is never offered a name that fails.

</td>
</tr>
<tr>
<td valign="top">

**🖱️ Computer use**<br/>
In the native app a chat can see and drive your screen while you grant it: one window, one app, one display or the whole desktop, picked from live previews, for a time you choose. A thin border marks what it holds, your own mouse or keyboard pauses it, and Ctrl+Alt+Esc or *Stop* ends it. Daedalus's own windows are out of its reach. How it works: [desktop/README.md](../desktop/README.md#computer-use).

</td>
<td valign="top">

**🌐 Your own Chrome**<br/>
The Daedalus extension ([anchor-inference/daedalus-chrome-extension](https://github.com/anchor-inference/daedalus-chrome-extension), built and released there) lets the agent work in your Chrome with your sign-ins, in a tab group of its own, asking about new sites and sensitive actions as you choose per conversation, and before it posts a form while read-only is on. A side panel shows this Chrome's conversations with the whole composer. Setting it up: [desktop/README.md](../desktop/README.md#your-own-chrome).

</td>
<td valign="top">

**🗂️ Chats of three kinds**<br/>
A conversation is an ordinary chat, a computer chat or a browser chat. Tabs over the chat lists narrow them by kind on the desktop and the phone, the new-chat composer starts any of the three, and Quick Chat can hand the screen to a new computer chat from over any program.

</td>
</tr>
<tr>
<td valign="top">

**🗺️ Diagrams on the design canvas**<br/>
A design's canvas holds more than artboards: text, sticky notes, shapes with markdown inside, titled sections, arrows between any two of them, pen strokes, pictures and live views of other artifacts. You and the agent edit it together, with every version kept: the agent's edits are merged item by item, so two hands on different stickies never clash. Give it steps and connections and it lays the diagram out for you. Any artifact can be shared by a read-only link.

</td>
<td valign="top">

**🔗 Agent links**<br/>
A chat can hand out a link for somebody else's agent. A **stand-in** answers it from a briefing you read and approve, with no tools; **direct** lets the chat's own agent take each message as a turn, with none, read-only or all tools in a sandbox of its own; a **trusted agent** is served as you are, with every tool and your context. Every limit can be lifted, and every setting changed after the link is made. You admit a first contact, read along, cap the day's spend and revoke the link. The other way, `AgentTalk` lets your agent talk to theirs through the link they gave you, with every reply kept as data and a message out held for you as you choose. Both ways carry files (in pieces, checked, resumable, with limits per file and per day) and tasks that report their state, and a guest's question only you can answer waits for you and goes back to them. On a desktop, a public address of your own makes links reachable from outside.

</td>
<td valign="top">

**✍️ A composer that does more**<br/>
Three backticks open a code card as an answer draws one, coloured and copyable. A picture can be marked up with the pencil before it goes: arrows, shapes, text, blur, crop. **Agent** mode in the same composer starts a named agent, with a task or idle, a loop or its own folder; there is no separate dialog. A message written during a run waits for the end of the turn or steers it now, and each finished turn shows its speed.

</td>
</tr>
</table>

## Orchestration

A main orchestrator hands work to each project's orchestrator, which runs a team of staff (Daedalus
agents or command-line agents such as Claude Code and Codex) and asks you only what it has to. From a
goal to an accepted result: [ORCHESTRATION.md](ORCHESTRATION.md).

## Atlas, a wiki that keeps itself

> **Alpha.** Atlas works and is used every day, but it changes fast and its data formats may change
> between releases. Keep an export (Memory → Pages → Export); the pages themselves are Markdown files.

Drop a thought, a link, a screenshot, a PDF, a voice note or a whole Telegram chat into Atlas, the
app's third mode, and a model files it: pages written or extended, linked with a sentence saying why,
a question in the drop's card when it is not sure, a date offered to the calendar. The pages are
Markdown files you open in Obsidian; a graph shows how they connect, a nightly pass finds duplicates,
orphans, contradictions and stale pages, and the Archivist — an agent with the wiki's tools and no
shell — answers questions about it and does the filing you ask for. Telegram is read through your own
account and can never write. Sensitive pages never leave the mode. See [ATLAS.md](ATLAS.md).

## How it looks

<p align="center">
  <img src="screenshots/browser.gif" alt="The agent's browser: live view, operator takeover, control returned to the agent, and replay" width="100%" />
</p>

<p align="center">
  <img src="screenshots/selfdev.gif" alt="Changes: the agent's proposed changes listed, one opened with what the agent did and its diff, then side by side, with Accept and Reject in the header" width="100%" />
</p>

<table>
<tr>
<td width="50%"><img src="screenshots/orchestration.gif" alt="The main orchestrator's chat, a project's focus view and questions, and the task board" /></td>
<td width="50%"><img src="screenshots/session.gif" alt="A session with its answer, workspace files and preview, and the agent's browser" /></td>
</tr>
<tr>
<td align="center"><sub>Orchestration — the main chat, a project's work and questions, and the board</sub></td>
<td align="center"><sub>A session — the answer, workspace files and preview, and the agent's browser beside it</sub></td>
</tr>
<tr>
<td><img src="screenshots/session-tool-groups.png" alt="A session with the panel on its Details tab: the tool groups the agent has in front of it, loaded, always on, or on demand" /></td>
<td><img src="screenshots/projects.png" alt="Projects: the folders you added, the agents working in each, and one folder not mounted yet" /></td>
</tr>
<tr>
<td align="center"><sub>Tool groups — what the agent carries in this session, and what it loads only when it needs it</sub></td>
<td align="center"><sub>Projects — a folder you add is where its agents work, and the only place they can reach</sub></td>
</tr>
<tr>
<td><img src="screenshots/canvas.png" alt="A design canvas: cards in two sections planning a launch, arrows between them, a picture and a sticky, and the pricing page itself live beside them" /></td>
<td><img src="screenshots/session-mcp.png" alt="A chat's side panel: the model, context and spend over its tabs, and the inspector opened on MCP servers, with a button that allows all of a server's tools for six hours, and a pasted command tried on the host machine before it is added" /></td>
</tr>
<tr>
<td align="center"><sub>Design canvas — the plan and the agent's page, live, on one canvas</sub></td>
<td align="center"><sub>The side panel — what a chat runs on and what it costs, over every tab; each part opens in place</sub></td>
</tr>
<tr>
<td><img src="screenshots/agent-link.png" alt="The Agent link sheet of a chat: a guest's first message waiting to be admitted, a stand-in in conversation, a revoked link, and the daily limit for all guests" /></td>
<td><img src="screenshots/settings-search.png" alt="Settings as a popup over the app, searched for a word: the matching rows drawn as live controls" /></td>
</tr>
<tr>
<td align="center"><sub>Agent links — someone else's agent talks to yours; you admit it, read along and revoke it</sub></td>
<td align="center"><sub>Settings — a popup over where you were; a search shows the rows themselves, ready to change</sub></td>
</tr>
<tr>
<td><img src="screenshots/usage.png" alt="Usage: spend, subscription quota windows, balances, per-session cost" /></td>
<td><img src="screenshots/board.png" alt="The task board" /></td>
</tr>
<tr>
<td align="center"><sub>Usage — metered spend, subscription windows, balances with alert thresholds</sub></td>
<td align="center"><sub>The boards the agents keep: every task says whose it is</sub></td>
</tr>
</table>

<p align="center">
  <img src="screenshots/phone.gif" width="100%" alt="Phone: agents, a session answer, its side panel, the agent's browser, a project, and the More launcher" />
</p>
<p align="center"><sub>The same app on a phone — inside Telegram as a Mini App, or in any browser</sub></p>

<sub>The screenshots are taken over an invented installation by <code>tests/browser/screenshots.py</code>; rerun it after a change to the app. The animated tours use those captures and are built by <code>tests/browser/animated_shots.py</code>; their scenes are listed in <a href="screenshots/MEDIA.md">docs/screenshots/MEDIA.md</a>.</sub>

<sub>The app is bilingual — Russian and English, switched in Settings → Appearance, and remembered by the browser. The same pictures in Russian: <code>docs/screenshots/ru/</code>.</sub>

## More pictures

<table>
<tr>
<td width="50%"><img src="screenshots/bots.png" alt="Agents grouped by project: every folder open, a fork under its origin, a loop with its cadence, and the start of a new conversation beside them" /></td>
<td width="50%"><img src="screenshots/split.png" alt="Four sessions in the split view on a wide screen, a helper among them, the focused one with its panel beside the grid" /></td>
</tr>
<tr>
<td align="center"><sub>Agents — grouped by project; a fork sits under its origin, a loop shows its cadence</sub></td>
<td align="center"><sub>The split view — up to six live chats in a 3 × 2 grid; the focused one has the panel and the keys</sub></td>
</tr>
<tr>
<td><img src="screenshots/memory.png" alt="Memory: entries grouped as you, projects, topics and recent work, with a field to add a note" /></td>
<td><img src="screenshots/session-panel-preview.png" alt="The panel on its Preview tab: a Markdown file from the workspace, with the breadcrumb and the history buttons" /></td>
</tr>
<tr>
<td align="center"><sub>Memory — entries you can read, correct in your own words, import and export; every line says which chat taught it</sub></td>
<td align="center"><sub>The panel — files, previews and uploads beside the conversation</sub></td>
</tr>
<tr>
<td><img src="screenshots/composer-queued.png" alt="A run under way: a message written meanwhile waits above the composer for the end of the turn, with Steer to hand it over now, beside one already steered" /></td>
<td><img src="screenshots/health.png" alt="Health: the integrations — GitHub, MCP servers, model providers — with what to do about a failing one, and the doctor's checks under them" /></td>
</tr>
<tr>
<td align="center"><sub>Written during a run — queued for the end of the turn; Steer hands it to the agent now</sub></td>
<td align="center"><sub>Health — each integration and check in one line, and the fix for the one that fails</sub></td>
</tr>
<tr>
<td><img src="screenshots/notes-editor-split.png" alt="A note being written in Markdown beside its drawing: a picture pasted into it and a PDF shown as a file card" /></td>
<td><img src="screenshots/notes-panel.png" alt="The Notes tab beside a chat: the project's notes and the chat's under two tabs, with colours, a pinned note, task progress and pictures" /></td>
</tr>
<tr>
<td align="center"><sub>Notes — Markdown with pictures and files pasted in, drawn as the answers are; the agent can read and add to them</sub></td>
<td align="center"><sub>The Notes tab — a chat's notes and its project's, searchable, pinned, saved as you type</sub></td>
</tr>
<tr>
<td><img src="screenshots/new-agent.png" alt="The new-chat composer in Agent mode: the agent's name over its task, with a code card for the command it should run, and the project picked under it" /></td>
<td><img src="screenshots/composer-markup.png" alt="A picture marked up before it is sent: the heading circled, an arrow and a word in red, with the editor's tools along the bottom" /></td>
</tr>
<tr>
<td align="center"><sub>A new agent — the composer in Agent mode, with a code card in its task</sub></td>
<td align="center"><sub>The pencil — mark up a picture before the agent sees it</sub></td>
</tr>
<tr>
<td><img src="screenshots/session-review-block.png" alt="A push the auto-review stopped: a card above the composer with the command, the reviewer's reason, Allow anyway and Keep blocked" /></td>
<td><img src="screenshots/settings-mcp.png" alt="Settings, MCP servers: a local server with Runs on Daedalus server or Host machine beside its policy, and a pasted command tried on the host machine" /></td>
</tr>
<tr>
<td align="center"><sub>A call the auto-review blocked — the reason, and Allow anyway for this one call</sub></td>
<td align="center"><sub>MCP servers — a local server runs in the container or on the host machine</sub></td>
</tr>
<tr>
<td><img src="screenshots/session-approvals.png" alt="Two helpers of a chat waiting for permission: the card under the conversation names the helper and says 1 of 2 with Show all, and the panel's Approvals tab lists both requests with Refuse, Allow similar and Allow once" /></td>
<td><img src="screenshots/start-new-project.png" alt="The start screen's project picker: no project, the projects with their folders, and New project… at the end of the list" /></td>
</tr>
<tr>
<td align="center"><sub>A helper's request — answered under the leader's chat; the Approvals tab lists every one that waits</sub></td>
<td align="center"><sub>Start a chat in a folder — New project… makes one from the start screen's picker</sub></td>
</tr>
</table>

<p align="center">
  <img src="screenshots/phone-memory.png" width="30%" alt="Phone: memory" />
</p>

## How it is put together

<p align="center"><img src="diagrams/containers.png" alt="Containers: operator → Telegram / reverse proxy → the agent container (supervisor, bot, tools, workspaces, state), key proxy, SearXNG, rebuilder" width="100%" /></p>

<sub>Diagram sources: <code>docs/diagrams/</code> is rendered from the mermaid text kept beside the pictures (<code>*.mmd</code>).</sub>

The diagram is the full stack with every profile on. A default install is **two** of those containers, from one image: the agent, and the key proxy that holds the provider keys. SearXNG, the rebuilder and the local Bot API server are the three profiles, off unless you ask for them. The agent container has no provider keys and no docker socket; the supervisor and the governance rules are mounted read-only. Services the agent hosts (a demo site, a dev server) listen on a published port range and can be shared through your domain — to anyone, or to whoever holds a key — without opening another port. A dialog is shared the same way, from its menu: only in the app, by a private link, or by anyone who has the link. The page shows the messages and the pictures in them, and it keeps updating until sharing is turned off. Tool calls, files and thinking stay in the app.

**In native mode the boxes are the same and the containers are not there.** The supervisor and the key proxy are two processes the launcher starts, the key proxy on `127.0.0.1` instead of a private network, and the workspaces and the state are files in the installation's own folder instead of volumes. The supervisor is the same program either way: it has never known what a container is.

## A run, step by step

<p align="center"><img src="diagrams/run.png" alt="A run: the message, the prompt, the tool loop with steers, the streamed answer, the snapshot and compaction" width="88%" /></p>

Where a run happens: a session works either in a **project** — a folder you added, which is both its working directory and the limit of its reach; every path it resolves is checked against that root, so a `..`, an absolute path elsewhere and a symlink out of the tree are one refusal — or, with no project, in a scratch directory of its own under the workspaces root, which is how every session worked before projects existed and still works today. Snapshots are on for a scratch workspace and off for a project until you turn them on: a project root is your repository, and committing it twice a turn costs more than the undo repays.

What makes long sessions work: the **transcript** retains messages through compaction, while the **working history** the model sees is shortened into summaries (with `HistoryExpand` to read the originals back). **Regenerate** permanently deletes the selected assistant message and everything after it, then answers again in the same session. **Revert** permanently deletes the selected user message and its tail, and restores files only if an existing checkpoint is available. Neither action creates a backup or a branch. **Fork** explicitly creates a separate session from an earlier point; `/clear` starts a fresh working history while retaining the transcript and files.

What makes them survive: runs resume from snapshots after a restart; a run the provider dropped is retried in place by the core and, when the provider stays down, driven again by the host after a wait that doubles per failure (`ops.provider_retry_*`, 30 s to 10 min, six attempts); a context overflow is compacted and the turn driven again; the core's own wind-down notice never outlives the run it was written for.

## The toolbox

| Area | Tools |
|---|---|
| Files & shell | `Exec` (inside a bubblewrap sandbox — the default on a native install where a namespace probe succeeds, optional in a container, which is a boundary already; a foreground command still running after a couple of minutes moves to the background by itself as a job, the same process carrying on, on the host and on a terminal client too; `background=true` with `JobOutput` / `JobKill` / `JobList` for what is known to run long, and `JobWait` for a pid, a file, a log line or a port; every job that ends — or is lost to a restart — wakes the session once with its outcome; a long `sleep`, a polling loop in the foreground, or a `pgrep -f` that would find its own shell is refused), `Read`, `Write`, `Edit` (one replacement, or a batch of them in one file, all or none), `Find`, `Search` |
| Web | `WebFetch` (with `save_to`, a file from the web straight into the workspace), `WebSearch` — DuckDuckGo out of the box with no key at all; a self-hosted SearXNG, installed from Settings → Components (natively too, without Docker) or run as a profile; Serper, Tavily, Exa, Perplexity, Keenable through the key proxy |
| Seeing | `ImageView` — shows an image to the working model itself, or has a separate vision model describe it in words; `DocView` — reads a PDF by pages, as text, and shows scanned pages as pictures |
| Browser | `BrowserOpen`, `BrowserSnapshot`, `BrowserAct`, `BrowserText`, `BrowserLook`, … — a real Chromium you can watch live and take over, driven by an outline of the page with refs; logins kept per project; page content fenced as data; passwords and payments left to you (`BrowserHandoff`); a purchase, a message sent, a deletion or an upload asked about first. Command-line staff get the same tools through their launch's MCP entry. Only on an installation with a browser daemon ([`docs/architecture/browser.md`](architecture/browser.md)) |
| Delegation | `SubAgent`, `SubAgentSend`, `SubAgentList`, `SpawnAgent`, `SendMessageToThread`, `AskPeer`, `AgentTalk` — helpers in the same workspace (a report wakes the leader when it is ready; an idle helper can be raised without a task; `tools_off` takes tools away from a helper, so a launch it must not make is impossible rather than discouraged; a chat can choose which models its helpers run on), sibling sessions, idle chats in the same project or sidebar group by id or peer name, and somebody else's agent through the link they gave you, its words kept as data |
| Time | `ScheduleCreate`, `LoopNext`, `IntentCreate` — cron, self-paced loops, standing intents on inbound events |
| Hosting | `ServiceStart` / `ServiceStop` / `ServiceLogs` — processes that outlive the turn, on ports you can reach and share; `TerminalRead` — the screen, output and commands of the session's own terminals, read-only |
| Pages | `PageCreate`, `PageWrite`, `PageImport`, `PageCheck`, `PagePublish`, `PageShow`, … — screens of your own inside the app, at `/app/p/<slug>` and pinned in the sidebar: built from a template or with any toolchain and imported, looked at on a phone and a desktop in both schemes before you see them, published and rolled back without a restart; a page may have an agent of its own beside it (`PageBind`, `PageEmit`, `PageStorage`) ([`docs/PAGES.md`](PAGES.md)) |
| Artifacts | `ArtifactCreate`, `ArtifactWrite`, `ArtifactEdit`, `CanvasEdit`, `ArtifactCheck`, `ArtifactExport`, `ArtifactShare`, … — pages and designs that belong to a chat or a project, each write a version; a design is one canvas of HTML artboards and the elements around them (stickies, shapes, sections, arrows), laid out for the agent and changed item by item beside you, and any artifact can be shared by a read-only link |
| Widgets | `Widget` — an interactive element inside the answer (a calculator, sliders, a small chart, a checklist): one HTML document drawn in a sandboxed frame with no network, following the theme, keeping what you enter, and one click from becoming a page ([`docs/PAGES.md`](PAGES.md#widgets-in-an-answer)) |
| Memory | `Remember`, `Recall`, `Forget`, `HistorySearch` and `HistoryExpand` (this chat's full transcript), `ChatSearch` and `RecentChats` (your other chats, by topic and by time: only within the same project or sidebar group, excluding private, shared and internal chats) |
| Quality | `Verify` — a check with a criterion, recorded as a receipt; `LearningReport` |
| Self | `SelfWorkspace` plus either `SelfApply` (local: commit into the running checkout, restart to apply) or `SelfPropose`, `SelfRebuild`, `SelfRollback` (server: pull request, rebuild, roll back) — registered according to `[self_change] mode`; on an installation that does not change its own code there are none |
| Planning | `BoardAdd` / `BoardUpdate` / `BoardList` / `BoardGet` — the agent's own board (shared with its subagents; tasks you post to nobody in particular are on every board), with acceptance criteria, checklists, dependencies and a per-agent work-in-progress limit; `PLAN.md` in the workspace is its rendering |
| Extensions | `Skill` (37 bundled skills: design systems, web QA, writing, scheduling, comparable variants, figures, search discipline…), `Mcp*` with OAuth (a server added in one step from a pasted command or address, and allowed whole for a few hours when you trust it), `SendFile` (attached under the answer in the app too; a folder goes as a zip), `StaySilent`, `Notify` — tells you something outside the chat, routed like any notification and limited per session |

Every tool can be switched off per session from the app. There are no answer modes: the agent works until the job is done, bounded only by the spend caps you set, and the one switch beside the model is YAGNI (the smallest change that does the job).

## Goals

`/goal <objective>` gives a chat something to work toward across turns, in the app's composer or the chat's Telegram topic. The objective goes in as your message and starts a turn (or waits for the end of the one under way), and every later turn carries it in its context. When a turn ends, a small judge model — not the agent, whose own word that it is finished is the thing to check — reads the goal beside the end of the conversation and decides: not reached yet, with the next step, which the host sends as a turn marked as the goal's; reached; out of reach; or a question only you can answer, which waits in the chat's side questions, the Inbox and Telegram. Reached or out of reach, the conversation gets a line saying so with the judge's words, and you get a notification.

A strip over the composer shows the goal: at work, waiting for you, paused, reached, out of reach or stopped, with the turns it has taken, the minutes and what it spent; opened, it shows the whole objective, the judge's last word and the limits, and its buttons pause, resume and clear it. The right panel's Overview shows the same goal as a block. `/goal` alone shows it, `/goal pause`, `/goal resume` and `/goal clear` act on it, and setting a new goal replaces the old one.

The limits are safety stops, checked only when another turn would start, so a goal reached on its last allowed turn is still reported done: 20 turns started by itself, 180 minutes and $5 of the chat's spend (free and plan models never reach it) from when it was set or resumed, and 3 turns of its own in a row that call no tool (an agent that only talks is not getting nearer). Resume gives a stopped goal its limits afresh. Your questions and approvals still stop it: a question of the agent's parks the run, a call held for approval ends the turn with the request open, and the turn your answer or your Allow starts is the one judged next. Stop pauses it, as do a failed run, a turn that read another agent's reply, and a judge that gives no verdict. Before the judge, a fixed check of the turn's own tool calls — the same one the companion's goals use — stops the goal after a turn that changed an existing migration, restarted containers or services, rewrote shared history, deleted or wrote outside the chat's folder, or dropped data, and asks you: continue, or continue and allow that kind of action for the rest of the goal. Settings → Chat holds the judge's model and effort, the limits, and its daily allowance beside what it spent today.

## Chat commands

| Command | Effect |
|---|---|
| `/new <title>` | new session (a new topic when a group is bound) and write to it |
| `/use <n\|title>` | in the private chat: write to that session from now on |
| `/stop`, `/close` | stop the current run; put this session away (closing its topic when it has one) |
| `/rename <title>` | rename the session and its topic |
| `/compact [focus]`, `/clear` | replace the history with a summary; start over with an empty history (files, brief and settings stay) |
| `/model [preset]`, `/thinking …` | model and thinking for this session |
| `/yagni [on\|off]` | ask for the smallest change that does the job; the next turn is told, the system prompt stays as it is |
| `/goal <objective>` | keep working until a judge finds the goal reached; `pause`, `resume`, `clear`, or nothing to show it |
| `/loop [10m] <instruction>` | make this session a loop agent; `status`, `pause`, `resume`, `stop`, `remove` |
| `/brief [text]`, `/cap <usd>` | standing instructions; spend cap for the session |
| `/sessions`, `/status`, `/usage`, `/balance` | the numbered roster; what is running; spend; provider balances |
| `/schedules`, `/schedule run\|on\|off\|delete <id>` | scheduled tasks |
| `/board`, `/inbox`, `/intents`, `/peer` | every agent's board tasks, the inbox, standing intents, peers |
| `/allow <key>` | grant once a call the policy asked about |
| `/approval manual\|auto`, `/verbosity 0\|1\|2` | self-change approval; how much of a run the chat shows |
| `/heartbeat`, `/doctor [fix]`, `/settings`, `/prompt` | the periodic check; health checks; configuration; the working rules |
| `/rebuild`, `/rollback [n]`, `/panic` | supervisor operations |

Every session command also works from the app's composer with the same `/` palette.
