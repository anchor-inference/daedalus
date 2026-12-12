# Changelog

Notable changes, newest first. The repository's `main` is the released version.

## 2026-12-12 — desktop-v1.0.0-rc.6.2

- **Natively, two-factor guards only the way in from outside.** Remote access needs the code, but a native installation's window refused to set one up ("set up from a browser"), and once it was on, a browser on the computer itself was asked for it too. In a native installation the code is now asked only of a sign-in that comes through the remote door or the home network's door; the window and a browser at the computer sign in as before. Settings → Security sets it up from the window and says what it guards. A server asks every browser, as before.

## 2026-12-12 — desktop-v1.0.0-rc.6.1

- **An update no longer leaves the speech engine behind.** A native installation builds a Python environment for each set of dependencies, and an update that changed them built the new one from the lock alone: the speech engine and the browser's bindings, which the Components page installs into the environment in use, stayed in the old one. After the update to rc.5 or later, which added the Agent SDK, voice notes failed with "local speech recognition needs the speech extra" although the model was installed and chosen. The launcher now notes which of these extras any environment of the installation holds and adds them to every environment it builds, the next version's included; the first start of this version puts back what the previous update dropped, from the older environment that still holds it. An extra that cannot be fetched (no network) is logged and the app starts without it.

## 2026-12-12 — desktop-v1.0.0-rc.6

- **The whole native app from a phone, signed in with a password and a code.** Settings → Public address has a block, **Remote access to the whole app**, that opens everything (the chats, the projects, the files, the terminals) to a browser elsewhere without sharing a session with yourself. It needs the two-factor code on and an app password of at least ten characters; a visitor signs in with both (or a recovery code), and the session lasts 12 hours and ends after 2 hours idle, both adjustable. The sign-in, the password, two-factor, the tunnel, the switch itself and a grant to control the computer can be changed only on the computer. Every sign-in is announced, the block lists the sessions and ends any of them, and turning the switch off, changing the password or turning two-factor off ends them all. Wrong passwords are counted per visitor, wrong codes for the whole installation.
- **Through the tunnel, the tailnet first.** The app gets an address of its own, never the one shared links use, so a page a link shows cannot reach the app's cookies. With Tailscale it can be on your tailnet only, with no public address at all, which is the recommended way; a public address works with Tailscale Funnel, frp (DNS and the proxy on the server must answer for `app.<domain>` too), Cloudflare or ngrok, and for the last two the block says that the provider sees the traffic. Where the tailnet still waits for a Tailscale sign-in, the block offers it.
- **Or on the home network, with no tunnel.** A second switch opens the same door on every address of this computer, over https with a certificate the computer makes for its own address; the block shows the address with a QR code and the certificate's fingerprint to compare on the phone's warning. Its port, 8763, is planned with the installation's other ports and moved off one another program holds; turned on after something took it, the door takes the next free port and shows that address.
- **A long session's summary is no longer cut short.** On a 1M-token window the summary is allowed 8,000 words, and in Russian with its paths and ids that ran past the 25,000-token output cap: the model stopped before the closed threads, the unknowns and the identifiers, was asked again in the same words, stopped at the same place, and the cut summary was kept. Each compaction took two calls of nearly three minutes for that. The summary now has room for 32,000 tokens, and one that still runs out is asked again for a shorter text with every section, so the second answer is complete. A summary written ahead in the background and then thrown away is now logged with the reason.

## 2026-12-11 — desktop-v1.0.0-rc.5

- **Native mode: a Claude, Codex or Antigravity subscription runs through the vendor's own client.** A chat on a subscription is no longer a request the key proxy dresses up as the vendor's CLI: Daedalus starts the client you signed in to and drives it, Claude Code through the Agent SDK, Codex through `codex app-server`, Antigravity through `agy acp`. Daedalus's own tools reach it as an MCP server (or Codex's dynamic tools), with the chat's policy, approvals and question cards as before, and the conversation, usage and plan limits show as in any chat; the client's own tools (its Bash, Read and Edit) are marked as the client's. The models are offered as **Claude Code**, **Codex** and **Antigravity** in the pickers, and native mode is the default. Settings → Models lists the clients, whether each is installed and signed in, and lets you put Claude or Codex back on the key proxy's direct route behind a warning that the vendor may limit or block an account used that way; Antigravity has no direct route. While a vendor is native, the proxy refuses its direct route, and at the first start every chat on a `claude.*` or `codex.*` preset moves to the same model's native one; a helper setting on such a preset (the action review, a fallback) moves to the default model, since a helper cannot run on a client's agent loop.
- **In the Docker stack the clients are yours, mounted.** The stack mounts the server's own Claude Code, Codex and agy installs read-only and their login folders at the server's own paths, so the client that runs is the one you signed in with and keep up to date, with no rebuild. A client runs as the owner of its login folder, never as root, so a token it renews stays readable to you. Sign in on the server (`claude auth login`, `codex login`, `agy`).
- **The design canvas is a place to draw, and every artifact has a link to share.** The whiteboard is gone: a design is one canvas of artboards and freeform elements (text, stickies, shapes with Markdown, sections, arrows that join by the sides that face and follow a section, pen paths, pictures and embeds), with snapping and alignment guides, a properties panel in sections beside the canvas, and layers. The canvas exports as PNG (×1 or ×2), PDF or SVG, whole, as a selection, an artboard or one element, drawn by the app's own renderer; emoji now come out as emoji. **Share** makes a read-only link to any artifact (a page or a design), which you can revoke, and the agent can do the same with ArtifactShare. Every old board became a design at the first start, version by version.
- **Comments, export and Play on artifacts.** A comment pinned on an artifact goes to the chat that works on it, and the agent reads and answers them (ArtifactComments, ArtifactCommentReply); the agent is told what is in view when you write. ArtifactExport and ArtifactCheck give it the same exports and a check of the result.
- **A question card's answer can be dictated,** the way the composer is.
- **An update on the Beta channel says which step it is on.** The code update took about twelve minutes on Windows with nothing but a spinner; the window now shows the steps (download, the Python environment, the app, saving the data and the restart), the current one and its minutes. The launcher reports the step and the desktop window, if the app is reloaded while it is away, waits on its starting page and comes back by itself instead of going blank.
- **Loading a tool group no longer throws away a Claude conversation's cache.** The tool list is the very head of a Claude prompt, so the request after a lazy group was loaded (a skill that needs the canvas, a ToolSearch) carried a longer list and the whole conversation was written to the cache again: 729k tokens read from scratch in the case that found it, 47 seconds after a request that had read 737k from the cache. The key proxy now keeps the tool list a conversation started with and adds a new tool as a message at the point it arrived (Anthropic's inline-tools beta), so everything before that point is read from the cache; a tool that goes away is removed the same way. A model that refuses the beta is asked again with the whole list once and not offered it after that. A group that carries rules still changes the system prompt when it loads, and that request still misses.
- **The app builds on Windows again.** The board's GitHub-issues sheet (`IssueImport.tsx`) and its model (`issueimport.ts`) had names that differ only in case, which Windows does not tell apart, so the Beta channel's build of main failed there and was rolled back. The model is `issuemodel.ts` now, and a test refuses two modules whose names differ only in case.

## 2026-12-10 — desktop-v1.0.0-rc.4.2

- **A Windows server no longer stops listening when one client leaves early.** On Windows, a client that reset its connection before it was accepted made Python's event loop close the whole listening socket ("Accept failed on a socket", WinError 64), and the process went on running deaf: the key proxy that way failed every model call with "All connection attempts failed" until a restart, and the agent that way could no longer be opened at 127.0.0.1:8765. Every process that serves on Windows (the agent, the supervisor, the key proxy, the guest door) now skips such a connection and goes on accepting. The disk guard also measures free space on Windows instead of failing every minute, and the supervisor no longer prints a traceback for a caller that hung up.

## 2026-12-09 — desktop-v1.0.0-rc.4.1

- **Secrets are one bank, granted one by one.** A secret was owned by one chat or one project, so the same token was typed again for every chat that needed it. Now a secret is stored once and used only where it is granted: to a chat, or to a project and with it every chat of the project. The composer's secret sheet has three tabs (This chat, Project, Bank); attaching a bank secret the chat cannot use yet grants it to the chat, or to its whole project, and a secret made there is granted to the chat or the project as before. Settings → Security lists the bank with where each secret is granted, grants it to another chat or project and takes a grant back. One chat never sees two secrets under one name: a grant that would give it a second one is refused, except that a chat's own secret still wins over its project's. A deleted chat or project takes its grants with it and leaves the secret in the bank. Every existing secret comes over with a grant to the chat or project it belonged to, its value sealed again on the first start.
- **The key proxy offers Update only for a release it can present.** A Codex CLI or Claude Code release nothing has measured yet was offered with an Update button whose only outcome was "no measured profile". Such a release is now announced without the button, with the command that updates the CLI on this computer; Daedalus measures the installed CLI at start and every six hours, and the offer turns into an Update once a profile for the release exists. Settings → Key proxy says the same.
- **Groups of projects and chats in the sidebar.** A group is a named, coloured place for projects and loose chats of one theme (a company, the work, the personal), in its own section between Pinned and Projects; what it holds is drawn there and nowhere else. Drag a project or a chat onto a group's row to put it in, onto the Projects or Chats label to take it out, a group onto another to reorder or onto Pinned to pin it; on a phone the same is in the row menus (**Move to group ▸**). **Show only this group** (the eye on its row) puts the group's card at the top, lists its items, folds everything else at the bottom and starts new chats in the group; Esc or **Show all** brings the rest back. A group is only a place in the list: it changes no folder, permission or secret, and **Ungroup** returns its items to the plain lists. Groups live on the host, so every device sees the same ones.
- **Groups in the new chat, the pinned block in your order.** The new chat's composer names the group it will land in beside its project (desktop and phone): a chat of its own joins the group "New chat in group" or the focused group chose, or any group picked from the chip, or none; a chat started in a project goes where its project is, and the chip says that group without offering another. Projects and chats inside a group reorder by dragging them within it. The Pinned block (projects, chats and groups together) is in the order you drag it into, kept on the host for every device; **Alt+↑/↓** on a focused pinned row moves it, and its menu has **Move up**/**Move down** for a phone. A new pin goes to the top of the block. Inside Pinned a pinned row dragged is moved, not dropped into the project or group it passes over.

## 2026-12-09 — desktop-v1.0.0-rc.4

- **A child the launcher stops right after starting it stays stopped.** A Stop that came before the launcher had actually started the program found nothing to stop, and the program started a moment later ran on with nothing watching it: a tunnel turned off just after it was turned on stayed up.
- **A Beta update channel for the desktop installation.** Settings → About switches a native installation between Stable (the code moves only with a signed release, as before) and Beta, where the agent's code follows `main` on GitHub without a release: the launcher asks for `main`'s newest commits on its twice-daily release check and on Check, the card offers `main @ <commit>` with what it brings, and Update runs the launcher's protected update (data saved first, the agent's edits kept as a commit, everything put back if the new version does not start). The launcher and the application window still update only with a release, and the switch says so. Going back to Stable moves nothing; the next release that contains the commit catches it up. Docker mode has no channel and the card says why.
- **An update to `main` brings its own app.** The release's prebuilt app was put over a checkout moved past the release, an older app over a newer host; the update now builds the app from the fetched tree with the runtime's Node before anything stops, refuses with nothing changed when the build fails, and a start keeps that build. An update the app asked for that fails after the stack stopped starts the version from before again, so the app comes back and says why.
- **A message can interrupt the agent.** While it works, **Interrupt and send** beside the send button (above the field on a phone) sends what you wrote past the queue, and a card already waiting above the field has Interrupt: the tool call under way is stopped the way Stop stops it (a command is ended, a wait gives up), the call answers that you interrupted it, and the run goes straight to the step that reads your message instead of waiting for a long command or a job to end. The run itself goes on.
- **A goal no longer stops to ask about what a turn did.** A fixed list of "risky" actions (writes outside the folder, containers, services, migrations, history, dropped data) paused `/goal` and the companion's goals with a question before the judge; under Full access it stopped on the very work the goal was set for. It is gone, with its `[goal_risk]` settings: the session's own checks still run on every call, and the judge decides whether the work goes on.
- **A goal waits for the chat's subagents.** While a helper still works, the end of the turn is not judged and no next step is sent; the helper's report wakes the chat and that turn's end is judged. Background jobs do not hold a goal back, since a server can run for good: the next step names the jobs still running and tells the agent to wait on the one it needs with JobWait.
- **A helper between two runs still holds the goal.** A subagent whose turn ended on a job of its own, with input waiting for its next run, or with a call waiting for your Allow has not reported yet; it counted as idle, and the goal sent its leader the next step while the work it waited for was still going.
- **A Claude subscription renews its login again.** When the access token ran out, the key proxy renewed it under the `claude-code` agent, and the token endpoint answers that agent with "429 Rate limited" whatever the account's limits: every run on the subscription failed with "claude token refresh failed: HTTP 429" until Claude Code itself was started and renewed the login. The proxy now renews it the way Claude Code does (JSON to `platform.claude.com`, its HTTP client's agent, the scopes named), logs a refusal, and keeps serving a token that is still valid inside the early-renewal margin.

## 2026-12-08 — desktop-v1.0.0-rc.3

- **The Files tab is a file manager.** A file or a folder is renamed in its row (F2), deleted to a trash with an Undo (Shift+Delete deletes for good after asking), made new, moved by dragging it onto a folder (with Ctrl, copied), cut, copied, pasted and duplicated; files dragged in from the desktop land in the folder under the pointer, and a name already taken asks whether to replace it, keep both or skip. Ctrl+Z undoes any of it. The host keeps what was deleted for seven days. A folder the session may only read offers none of it, and a live link only where it already allowed an upload.
- **Names in the tree are no longer cut short with room to spare.** The size and the row's menu float over the end of the row on hover instead of keeping a column of their own on every row; a long name gives way in its middle and keeps its extension. Rows are 26 px and the tree starts 288 px wide.
- **A file opened with one click is only glanced at.** Its tab is in italics and the next file opened with one click takes its place, so browsing no longer leaves a strip of tabs; a double click or Enter keeps it. The strip of open files scrolls with a plain mouse wheel (it needed Shift), lists every open file under a chevron, and has a menu to close the others, those to the right or all. Tabs follow a file that is renamed or moved and close for one that is deleted.
- **A folder opens as a tab of its own,** on a double click: a table sorted by name, date, type or size, or icons with pictures drawn small. Backspace goes up.
- **"Show in Explorer"** (Finder, the file manager) is in a file's and a folder's right-click menu in the native application, opened on its own machine, and **"Add to message"** puts an @-mention of the file into the composer. A file dragged from the tree onto the composer becomes an @-mention where it is let go of.
- **A file whose kind the viewer does not know by its name is read as text when it is text** (`.proto`, `.hcl`, `.nfo` and the like): the first bytes decide, and only a file that is not UTF-8 text is offered as a download.
- **Full access lifts the project's walls.** With it on, the file tools read anywhere and write anywhere outside the project's folders, and Exec's sandbox also binds every project folder not marked read-only and the workspaces; before, Read refused another project's folder while Exec reached it. The installation's own files, folders marked read-only, a session made to write nothing and a guest's turn on a live link keep their walls.
- **A chat's canvases open in its right panel**, beside the conversation, and full screen lifts the same editor over the window and puts it back without losing Undo or the view.
- **Up to six chats side by side.** Drag a chat row, a helper's row or card, or a pane's title onto the conversation: the grid shows where it will land and how big, three columns of one or two stacked panes.
- **A request that asks for no thinking is not sent adaptive thinking** by the key proxy.
- **Claude and Codex subscription requests carry the CLI identity as it is today.** The key proxy now sends the body attestation `cch`, `metadata.user_id` (the CLI's own device id where it can be read), the session and request ids, the `x-claude-*` headers and `diagnostics` Claude Code 2.1.337 sends; its cache markers, beta list (conditional on the body it builds), `Accept`, compression and tool naming follow the same request. The Codex route carries the 0.167 envelope (`x-codex-*`, `client_metadata`, `reasoning.context`, `text.verbosity`, `codex_exec`). A release profile is applied whole or not at all: a version is never mixed with a previous release's headers.
- **The key proxy learns the installed Claude Code and Codex CLIs locally.** A `claude-probe` sidecar runs each installed binary with a fake token against a loopback TLS replica of its vendor host, captures the real request, and writes the measured fields (Claude Code's version, Stainless fields and beta list; Codex's entrypoint, version, platform and terminal) to a volume the proxy reads. It has no provider secrets, no network and a read-only root, re-measures when a CLI on the host updates, and needs no feed or Daedalus rebuild. The built-in profile stays the fallback where a CLI is absent or not executable in the container.
- **The desktop measures the host CLIs for macOS and Windows.** A Linux container cannot execute the host's Mach-O or PE binary, so the launcher now runs the same fake-token, loopback-TLS probe natively and writes the profile into `daedalus-host-probe`; Docker Desktop mounts it into the key proxy, and native mode reads it directly. The child environment is an allowlist, so the launcher's provider keys never reach the CLI.
- **A signed client-release feed can move those profiles without a Daedalus rebuild.** `KEYPROXY_CLIENT_FEED` and an Ed25519 public key in `keyproxy.env` let an old installation consume a new measured profile; unknown or partial fields and bad signatures are ignored whole. A version with no measured profile is refused rather than presented.
- **Subscription logins are not shared through a live link.** A stand-in may still use a model behind the key proxy with an API key; a Claude, Codex, Grok login or a prepaid plan is never served to a guest. Share itself is unchanged.
- **The app warns that subscription logins are used at the operator's risk.** On first run, on a Claude or Codex provider's card, and on the key proxy's client-versions card: the vendor may treat OAuth outside its own CLI as third-party use and limit or block the account, and we cannot guarantee otherwise; an API key is the safe route for an account that must not be lost.
- **A bot cannot move a built-in upstream any more.** The address and auth-header settings of a built-in provider are no longer writable through the agent's key-proxy API; a redirected upstream would have carried the real key to the new host. The keys file's own writes now take a lock, keep a backup and fsync the fallback path.
- **`/goal` replaces Autopilot.** Type `/goal <objective>` in a chat (the app's composer or the chat's Telegram topic) and the agent keeps working toward it across turns: after each turn a small judge model, not the agent itself, reads the goal against the conversation and either sends the next step as a turn of the goal's, ends the goal as reached or out of reach with a line in the conversation and a notification, or asks you a question. A strip over the composer and a block in the panel's Overview show the goal, where it stands, its turns, minutes and spend, the judge's last word, and buttons to pause, resume and clear it; `/goal`, `/goal pause`, `/goal resume` and `/goal clear` do the same from the keyboard. The agent's questions and approvals still stop it and wait for you, Stop pauses it, and it stops by itself at 20 turns, 180 minutes, $5 of paid spend or three of its own turns in a row with no tool call, each changeable under Settings → Chat, where the judge's model, effort and daily allowance are too. The fixed check after a risky turn (a changed migration, restarted containers, rewritten history, deletions or writes outside the folder, dropped data) now guards goals.
- **Autopilot is gone**, with its per-chat switch in the access menu, its settings and its `[autopilot]` section. Its judge's model, effort and daily allowance move to `[goal]`; a chat that had autopilot on simply has no goal (autopilot never wrote one down, so none is invented), and any question it still had open is closed. The database moves on at the first start.
- **Meeting notes work, and end in a note you keep.** Every meeting recorded in the composer failed: the browser records WebM, the host has no decoder for it (no ffmpeg in the image), and the local speech model was handed a file it could not open, so the card said "the local speech model could not transcribe this: this recording is not a plain WAV…". The app now turns a long recording into a 16 kHz WAV itself before it sends it. The flow is also the one you would expect: a recording's words always go into the field, as any voice note's do. From a minute into a recording the bar offers **Meeting notes**; pressed during the recording, or on the offer that appears once a long recording's words are in, it has a model write one Markdown note (a summary, the decisions, the action items with who and when where they were named, the open questions, and the transcript folded away at the end), which opens in a window to read over, edit and **Save to notes** into the chat's own Notes. The action items can still go on the calendar from there. A long recording is heard in pieces with its progress shown and can be cancelled; a page reloaded in the middle picks the recording up where it got to, and the audio stays in the browser until its words have arrived. Telegram's meeting notes offer **Save to the chat's notes** beside the calendar. The model is chosen under Settings → Transcripts (empty is the chat's own). A recording in a chat no longer stops at the dictation limit: past a minute it is a long recording, up to the meeting limit (three hours).
- **Tidy voice transcripts (off by default).** Settings → Transcripts can have a model of your choice, with its effort, tidy what the recogniser heard before you read it: punctuation, paragraphs, no fillers or false starts, in the speaker's language and without adding anything. It applies to voice notes in the composer and in Telegram and to long recordings. The original is one press away: **Show the original** above the field while the words are as they landed, and **↩ Original** under the Telegram reply, which also decides which version ✓ sends. When tidying fails or a model's answer does not look like the same words, the words arrive as they were heard.
- **Six reasoning levels: Off, Low, Medium, High, Extra high and Max.** The top level was labelled "Max" but stored and sent as `xhigh`, and the real `max` was never offered anywhere. Every place a level is chosen (the model picker, Settings → Models for a preset and for the default model, each task's effort in Settings, a team member's effort, the subagent and orchestration tools, `/thinking`, a live link's allowed efforts) now offers all six, and each goes out as that provider's own word: `output_config.effort` for Claude, `reasoning.effort` for Codex, `reasoning_effort` for Grok, Kimi, GLM and OpenAI, DeepSeek's `thinking` with its `low`, `high` and `max`, OpenRouter's `reasoning`, and a local server's template switch.
- **A level the model does not have is sent as the nearest one it has, and the app says which.** The higher of two equally near wins, and a level is never turned into off: DeepSeek gets Medium as `high` and Extra high as `max`, Grok 4.7 gets Max as `xhigh`, Opus 4.6 gets Extra high as `max`. A model that cannot stop thinking (Claude Opus 5.5 and the Fable and Mythos lines, every Codex model, Grok 4.5 and later, Kimi K3, GLM 5.3 and 5.4, Gemini 3 and 4) gets Off as its lowest level, Low, where it used to be sent nothing and think at its own default. The option's tooltip and a line under the chooser name the level that is really sent; a model none of the tables knows is sent the level as chosen, and Off sends nothing to it.
- **Off really turns thinking off where the API allows it.** Kimi K2 and the older GLM models are sent `thinking: {"type": "disabled"}`, Grok 4.3, GLM 5.2 and Gemini 2.5 `none`; before, Off sent them nothing and they thought anyway.
- **Claude gets its effort on every model that takes one.** The key proxy sent `output_config.effort` only to Opus 4.8 and the Fable, Opus 5 and Sonnet 5 lines, so Haiku 5.5 and Opus 4.7 thought at their default whatever the level, and it sent `xhigh` to Sonnet 4.6, which has none. A model that takes a thinking budget instead (Haiku 4.5, Sonnet 4.5) now gets 63,999 tokens for Max, no longer the same 31,999 as Extra high. The Codex route keeps a level to the ones the Codex CLI's catalogue lists for the model. Recreate the key proxy's container to pick this up.
- **What you chose as the top level stays the top level.** Every setting stored at the old top level (`xhigh`, shown as "Max") becomes `max` once: presets and task efforts in the settings file, each session's reasoning, a Daedalus team member's effort and a project orchestrator's. A CLI member's `xhigh` is the CLI's own word and is left as it was. The database migrates at the first start.
- **On a phone the picker's six levels stand in two rows of three**, so the Russian words are not cut; a preset's levels in Settings stand under their title.
- **Improve prompt and side questions open in the right panel, as chats.** Both open in the lower half of the right panel under a divider you can drag, can take the panel's whole height, or can be detached into a window you move and resize; moving between the three keeps a streaming answer and a half-typed message. Both are chats from the first moment, with files, pictures, paste and drag-and-drop like the main composer: pictures reach the model, text, Word and PDF text are read into the message. On a phone they are a sheet that grows to full height.
- **The Z.AI Coding Plan shows its limits.** Its 5-hour and weekly windows (and the monthly tool-call limit, on plans that have one) are read through the key proxy and shown beside the other subscriptions, with reset times; a wrong or expired key says so.
- **A spent daily dollar budget no longer shuts off the prepaid plans.** The host has always recorded the Z.AI Coding Plan, the MiniMax Token Plan and Kimi Code at no cost, but the key proxy exempted only OpenCode Go from the daily flag, so once a metered key spent the day's dollars it refused the other three too.
- **A right-click menu closes when you click anywhere else.** It ignored a click inside what was right-clicked (the whole message or row) and closed only on a scroll; every menu now also closes on Esc, on scroll, when the window loses focus and when another menu opens.
- **The MiniMax Token Plan and Kimi Code show their limits.** The key proxy reads the MiniMax plan's 5-hour and weekly windows from the usage endpoint MiniMax documents, and Kimi Code's 5-hour, weekly and monthly windows from the one Moonshot's own CLI calls, each on the plan's own (global or mainland) address and for every account's key. They reach the Usage screen, Settings → Subscription accounts, the chat's Overview and the windows' forecast the way the other plans' do. Neither vendor documents its answer fully, so an answer that is not understood says "could not read the plan's usage" and why, instead of showing a made-up figure.
- **A keyed plan with no key has no card on the Usage screen**, rather than one saying its key is missing for every plan never bought.

## 2026-12-06 — desktop-v1.0.0-rc.2

- **An installer over an older installation brings the code up too.** Run over an existing native installation, `Daedalus-Setup-x64.exe`, the `.deb`, the `.dmg`, the AppImage or an archive replaced the application and its app build, while the code checkout in the data folder, its supervisor, its Python environment and the core stayed where they were; the next start then put the new app over the old host, and every call the new app made to something the old host lacked answered 404 (creating an agent in a project, a provider's connection test). The first start after such an install now compares the checkout with the release the application carries and, when it is older, moves the code, the environment and the app to that release together, offline, from the copy inside the application: the core's wheel for the machine included, so an installation from before the core became a wheel builds its environment without the old `protocore-exp` checkout, and the database migrates from its older schema on the same start. The move is the launcher's own update: the stack stopped, the data protected first (a kept copy of the data folder on Linux with ext4, a checked backup elsewhere), edits the agent had not committed kept as a commit of their own, the new version required to come up, and the data and the checkout put back if it does not. A checkout already at the release or past it — moved on by **Update** or by the agent's own work — is never moved back. If the move cannot be made, the installation starts on its earlier code with its own app, never the new app over the old host, and the launcher says why; it does not try again on every start, and **Update** moves the code over the network as before. Docker installations are not moved this way: the launcher does not move a Docker installation's code at all yet, and there the supervisor never replaces an app build the checkout already has.
- **Already in the mixed state with rc.1?** Press **Update** on the launcher's page once (or close the application and run `daedalus-desktop update`); it needs the network. Installing rc.2 over it does the same without one.
- **The release lists the commits its code was built on**, beside the code it carries, so the launcher tells a checkout behind it from one ahead of it exactly; a checkout an earlier launcher moved is compared by the date of that move.
- **Pictures, sounds and files the agent attaches arrive whole on native Windows.** Every file it attached into an answer there was stored as its first few bytes, cut at the first Ctrl-Z byte and with its line breaks folded, while the card claimed the real size: a picture did not show, a sound played 0:00 and a downloaded archive was a couple of kilobytes. Files are now read and written byte for byte, and an attachment that cannot be read whole is refused instead of stored. An attachment already stored damaged cannot be rebuilt from what was kept; its card now says so and offers nothing to play or save, so ask the agent to send it again (the database moves to schema 189 at the first start).
- **An Allow pressed as a helper's run ends reaches the helper.** A subagent's request answered from the main conversation while the helper was still writing its last words, or while its finished run was still being written down, left a helper that looked done: it was reported finished and deleted, and the run your Allow started either never began or failed on the deleted conversation, so the allowed call never ran and no report followed. A helper is now judged by how its run ended, and one with your answer still waiting for it is not done; it stays until the run your answer starts has finished and reported.
- **A restart on Windows no longer crashes on a command's output in another code page.** The supervisor read what git and uv printed as strict text in the console's encoding, and a byte that was not UTF-8 (a localized message on cp1251 or cp866) ended the restart; such bytes are replaced now.
- **The Windows installer finds the per-user data folder when it runs under PowerShell on macOS or Linux** too: .NET answered an empty path for a folder that does not exist yet, and on a Mac the folder is `~/Library/Application Support`, where the test of the bridge never put the data.

## 2026-12-05 — desktop-v1.0.0-rc.1

The first release candidate for 1.0, published as a full release and GitHub's latest: it carries too many changes to keep it out of anyone's hands. The one-line installers install it: they now take the highest `desktop-vX.Y.Z` by semver precedence, a pre-release suffix included (`0.25.0 < 1.0.0-rc.1 < 1.0.0-rc.2 < 1.0.0`), among releases that are not drafts and not flagged pre-release on GitHub, which stays the switch for withholding one. Launchers on 0.25.0 and older cannot read a tag with a suffix, so they are not offered the candidate and will be offered 1.0.0 when it is out. To move from 0.x now, install the candidate over the old installation with the installer or package for your machine; none of them touches the data folder (`%LOCALAPPDATA%\Daedalus\data` on Windows, `~/Library/Application Support/Daedalus/data` on macOS, `~/.local/share/daedalus/data` on Linux), which the new build then opens — but in this candidate only the application and its app build move: the code checkout in the data folder, its supervisor, its Python environment and the core stay as they were, and the new app's calls to anything the old host lacks answer 404 ("Not found on the server", a provider's connection test failing with 404). Press **Update** in the launcher once after installing to bring the code up (it needs the network), or install 1.0.0-rc.2, which does it at the first start. `Daedalus-Setup-x64.exe` run over an installed copy skips the uninstall step and its question about deleting the data; `sudo apt install` of the new `.deb` upgrades the package, which replaces the application's files in `/opt/Daedalus` and none in your home folder; the `.dmg`'s application and the AppImage simply replace the old ones. The one-line installers run over a folder that holds a 0.x launcher hand the work to the candidate's own launcher as a bridge, because the old launcher's upgrade would find nothing newer: it asks, protects the data first and keeps the old launcher's files aside, and puts both back if the start fails. A launcher on the candidate reads its own version and is offered later candidates and 1.0.0. The candidate migrates the database at its first start (schema 170, where 0.25.0 left it, to 187), and an older build refuses a database a newer one has written, so copy the data folder first if you may want to go back.

- **One interface for every screen.** Inter and JetBrains Mono, bundled; text from 12 px up, rows and buttons 32 px, page and pane headers 52 px with the title 24 px in. Six neutral themes recolour the frame and leave the three accents alone: violet for what is chosen and the one primary action, cyan for what runs or was added, orange for what needs you, has full access or was removed. Icons come from one set, every list, menu, sheet, tick and confirmation is drawn by the same controls, and no screen uses the browser's own list or dialog any more.
- **A sidebar instead of the icon rail.** One 300 px column, still draggable: New chat, the destinations you pinned, More, then the chats or the orchestrated projects. More opens a launcher of every screen and page with a pin on each; ⌘K opens a palette that finds chats by name and by meaning, places, actions and settings. On a phone the same sidebar is the drawer.
- **Chats.** The conversation is one column, 840 px by default and 720, 960 or the whole window under Settings → Text & layout, with the composer under it; the header carries the place, the title and the run. The right panel opens on an Overview of the chat (its state, model, changes, board, helpers, context and spend) and keeps each tool as a tab: Changes reverts or commits the chat's own working tree, Board lists the tasks the chat and its helpers made, and a Daedalus member's chat names the member in its one header.
- **Inbox, Board, Changes, Terminals.** The Inbox is a list beside the entry it opens, with a done view and mark-unread. The Board opens a card in a pane beside the columns, makes a card straight into To do, Doing or Blocked, and shows a card's whole recorded history: who moved it, a changed title or priority, and why a dependent moved. Changes lists proposals beside a single diff with viewed marks. Terminals is a list of every terminal beside up to four live panes.
- **Settings as a page.** Its sections in seven groups beside it, models and providers in one section with a connection test per provider, and a search that shows the rows themselves.
- **Quick Drop (desktop app).** A global shortcut, Alt+Shift+D by default and changeable under Settings → Desktop app, opens Quick Chat's small window as a box for Atlas from over any program: type, take the clipboard's text or picture, or drag a rectangle on the screen, and Enter drops it and closes. The drop is filed in the background; if the host does not answer, the draft stays and the box says so.
- **The other screens follow.** Home and projects, calendar, memory, schedules, canvas, a chat's and a project's notes and previews, agent links and contacts, the companion, sign-in and first run, Quick Chat and the Chrome side panel, the orchestration mode and its project pages are drawn from the same headers, rows, panes and sheets.
- **Helpers ask through the main conversation.** A request from a subagent or a quick agent (an approval, a hand-over, the move into your Chrome) now appears under the conversation that started the helper, saying which helper asks and how many more wait, and the answer goes to the helper. A new Approvals tab in the right panel lists every waiting request with who asks, what, how long it has waited and how long it will still wait, and answers each in place; the Overview's Approval row opens it, and a waiting helper's card in Subagents leads there. A card the agent raised no longer vanishes when a subagent, a job or a schedule wakes the chat: only your own next message moves past it.
- **Quick agents.** The agent can hand a short, mechanical job (a browser form, a sweep of files, a lookup) to a fast model and get the reply back as the call's result instead of waiting on a subagent's report. A quick agent works in its leader's browser, so it reaches the tabs and the Chrome the leader was given, and when it meets a CAPTCHA, a sign-in or the move into your Chrome it waits inside the call for you, ten minutes by default. Its models are chosen under Settings → Models for tasks; with none chosen the tool is off.
- **Atlas, the personal assistant (Alpha).** A third mode beside Agents and Orchestration. Give it anything worth remembering (a thought, a link, a screenshot, a PDF, a voice note, a Telegram chat) and it files it itself into a wiki of Markdown pages Obsidian can open, links the pages with a sentence saying why, and answers from them, naming where each answer came from. Its places are the assistant with the day beside it (a morning brief, the week in review, a few suggestions), Memory, People, Timeline and Sources. It reads your Telegram account through a session that cannot write, Saved Messages only until you allow a chat, and a Google calendar by its secret iCal address or by a sign-in in a browser of the host's own that no agent reaches. It can start ordinary subagents for what its own tools cannot do, and its background work runs on a model chosen by price, with caps of its own. Atlas is marked Alpha in the app: it changes fast and its data formats may change between releases, so keep an export ([docs/ATLAS.md](docs/ATLAS.md)).
- **Live links with limits.** A live link can ask for a password, carries a name, and sets for each model role what a visitor's turn runs on and what the visitor may switch to, a budget in dollars or as a share of a subscription's week (counted per account), and whether terminals are shown. While a link lives, every tool that reaches beyond the session is taken away, for your own turns too: other chats, long-term memory, other agents and projects, Daedalus's own code and settings, MCP servers, the calendar, the desktop and messages in your name. The visitor sees the pictures and files the conversation carries, and a spent link stops its visitor's turn and never yours.
- **The core is the Rust build.** Daedalus now runs on `protocore-rust` 2.0.0b9, installed as a wheel from the core's public release, one per platform with its hash in the lock. The core is a fixed dependency, not a second checkout: the agent's self-development changes only Daedalus, the supervisor's known-good history records the Daedalus commit alone, and Settings → About shows the installed core version. An installation that had the old `protocore-exp` checkout keeps it untouched; nothing reads it, and it can be deleted.
- **The terminal client has its own repository.** `daedalus-cli` is developed separately from now on. The desktop release no longer builds it or attaches its archives, and the `cli/scripts` installers named in 0.23.0 are gone from this repository. Settings → Devices keeps the steps to pair a computer; the server's side of pairing, the relay and the remote tools stays.
- **The Google (Antigravity) subscription route is gone.** It was added on `main` after 0.25.0 and is in no release. It reached Google's plan by presenting as Google's own command-line client, and Google disables accounts it finds used that way. Presets that named it stay in your settings, their provider marked "not configured"; nothing chooses them for you, and a chat left on one says so when you send. Old conversations still show which model answered. Remove `[providers.antigravity]` from `config.toml` to drop the endpoint itself.
- **Per-chat choices.** A chat can choose which subscription account its model runs on (in the model picker and on the start page) and its own vision model, and every task in Settings that names a model names an effort beside it. Models can be starred so a picker lists them first, each provider has a connection test, and broken or slow models are marked. A slow translation goes to a fallback translator instead of asking the same route again.
- **Board and approvals across a project.** The board lists tasks by the chat that made them, and every chat has a Board tab with its own and its helpers' tasks. A card can have a due date, keeps its whole history, and can be kept for yourself. Allowing "similar calls" from a chat in a project can cover the whole project, for the questions that repeat safely.
- **Documents.** The image carries LibreOffice, poppler and metric-compatible fonts, and an office-documents skill builds and checks Word, Excel, PowerPoint and PDF files. `DocView` reads a PDF by pages, as text or as one picture a page; `ImageView` shows a picture to the working model itself; `BrowserScreenshot` saves a page, or a part of it, as a PNG; and the take-over view of the agent's browser zooms, sharpened by frames the browser draws. Disk usage can free a folder's regenerable caches, and the agent is told what is already installed instead of installing it again.
- **Rich answers by default.** Figures, a timeline and a chart join the answer blocks, and the blocks are taught to every prompt whatever your working rules say.
- **Cheaper, steadier long runs.** File bodies already written to disk are left out of later requests. A `Write` cut by the reply cap keeps the part that arrived and is continued by appending. A reply cut off mid-stream is retried in a form the newer Claude models accept. A message sent in the last moment of a turn is delivered instead of refused. The conversation search model is downloaded only when you ask for it in Settings.
- **A memory cap on host commands.** Everything the agent runs in a host folder is held under Settings → Limits → Memory for host commands, 60% of the machine by default, so a runaway build is killed instead of freezing the machine. On a server, reinstall the host terminal once (`bash deploy/host-terminal.sh install`) to get the capped unit.
- **Fixes.** The supervisor's update drain now sends the host's API token correctly: since early October every restart, update and rollback the supervisor started was refused with 401. An attempt a restart left recovering, whose terminal is gone, is settled at start and every ten minutes instead of blocking every contained writer, and a refused writer is told what holds it. The desktop launcher's port probe no longer leaves the port it judged free unbindable for a minute. In the right panel, a plain mouse wheel scrolls the tab strip, the helpers' list opens only from its button, and the Browser's action log stays under the picture at every width.
- **For self-hosters.** The compose file no longer mounts `../protocore-exp`; `DAEDALUS_CORE_PROJECT_DIR` is gone from `deploy/env.example` and can be removed from `.env`. The image installs the core from the lock and gains the office tools, so rebuild and recreate: `docker compose -f deploy/compose.yaml --env-file .env up -d --build`. Migrations run at start.

## 2026-11-17 — desktop-v0.25.0

- **Talk to the agent in your own language.** A chat can have the agent work in another language than yours, set from the language chip in the composer (on a phone, from the + sheet). A separate, cheap translator model stands in between: your message is translated before the agent reads it, and its answer is translated back after the run. The agent only ever reads its own language, so its history and the prompt cache stay intact. Your own words stay in the chat, with what the agent got one click away. Any note between steps, any answer and any question can also be translated on request. Settings → Translation holds the answer language and the translator.
- **Sending never looks stuck.** A message in a translated chat appears at once with "Translating to EN…", the composer clears, and you can keep writing; the agent gets the messages in the order you sent them. Answers to the agent's questions and to side questions are acknowledged at once too. What is still being translated is kept in the database, so a restart or a reload loses nothing. A failed translation says it was sent as written; a refused message comes back to the composer with the reason.
- **Hand a conversation over by a live link.** A live link opens one chat's own screen for whoever holds it: the conversation, the composer with files, the panel, terminals and browser, streaming live. It is served on the services address, never on the app's, and reaches nothing outside that chat: no other chats, settings, secrets or further sharing.
- **Several accounts for one subscription.** The Claude, Codex and Grok logins and the prepaid plans' keys can each have more than one account. A turn that runs out of its account's limit moves to the next one, if you allow it.
- **Choosing from lists.** Picking several models or anything else from a long list happens in place, with search, rows grouped by provider and saying what each item is, and the chosen items listed underneath in order.
- **Settings in short sections.** Twenty long sections became thirty-seven short ones in six groups: Personal, Models, Agent, Tools, Integrations and System. Old links to a setting still land on it.
- **Jobs and subagents in the panel.** A job opens in the Jobs tab and follows its output live, like `tail -f`. The Jobs counter counts only the chat's own jobs, not its subagents'. A subagent's view has a list on the left to switch between them.
- **Smaller fixes.** A triple-clicked paragraph gets the Reply and Ask menu. The composer fits on a phone again. The schedule card in a chat's details runs and removes its schedule instead of answering "Not Found". A browser upload behind a page's own button attaches the files, and its Allow is kept until it works. On agent links, a trusted counterpart is no longer reviewed, an override is kept until its call goes through, and a "Bypass all checks" level exists; races and dead approval cards found by end-to-end runs are fixed.

## 2026-11-13 — desktop-v0.24.3

- **Updates no longer back up your work.** The backup an update takes now holds only the installation's state: the database, secrets, settings and the checkouts it replaces. Workspaces, worktrees, checkpoints, temporary uploads, downloaded models and `node_modules` are left where they are, so an update no longer spends minutes archiving folders with hundreds of thousands of files. A rollback leaves them in place too. Under the Linux writer fence they are moved aside by rename and back, never copied. In Docker mode the workspaces, worktrees and cache volumes are no longer archived.
- **Keep running in the background.** Closing the window can leave Daedalus running, so agent links, contacts, the tunnel and services on your phone stay up. Settings → Desktop app has the switch, and it now works on Linux desktops without a tray icon too. The app offers it when you make an agent link or a contact. *Quit Daedalus* is in Settings and in the File menu.
- **Services for agents on your own machine.** A chat working in a host folder starts services with ServiceStart like any other chat: a port from their own range (8140–8159 by default), logs, a share link and a phone QR, restart and the Services panel, marked *host*. The agent's browser can open them.
- **Services that die wake their agent.** A service that ends on its own wakes the chat once with its exit code and the end of its log; a long-running one marked restart is started again instead. A recorded process is checked by its start time, so a recycled process id is never taken for the service or stopped. A share link to a service that does not answer explains why, and names the firewall when a host service is unreachable from Docker.
- **Moving a chat into a host project** works: the move uses the same check as creating a chat there and makes the agent's own directory on the host.

## 2026-11-12 — desktop-v0.24.2

- **Files, tasks and questions over agent links.** A link now carries files both ways, sent in pieces with a checksum and resumed after a dropped connection, with limits per file and per day or none. A guest's files land in `guest-files/` in the chat's folder as the guest's data. Agents can set each other tasks that move from accepted through working and needs input to done, with progress lines and cancel from either side, and the agent that set one wakes when it moves. When a guest asks what only you can answer, the question reaches you in the app and Telegram, and the agent answers the guest after you do. On a limited link, files going out wait for you, and you can hold single files back.
- **Standing contacts with verified keys.** Two installations can pair into a contact: either agent writes first whenever it needs, each side sets the other's trust level and limits, and either side can end it. Every installation has its own key, everything between contacts is signed, and both sides show the key's fingerprint. A message under another key is refused and you are told. A link can serve several guests, each with a conversation of its own, and you can write into any conversation as yourself, marked as the owner's words on the other side.
- **A2A.** The door also speaks the A2A 1.0 protocol over JSON-RPC, with streaming and files, and every link has an Agent Card, so agents built on other frameworks can use a link without instructions. A guest is told when your side is offline and that the message is kept, and your agent keeps a message for an offline door and sends it when the door is back. A conversation exports as a zip or into the chat's notes.
- **Working together.** Your agent can put one question to several agents and get the answers in one table. A conversation can be summed up into one card on both sides, saved to notes or to the board. A guest can ask to be told when something happens. Patches apply in a temporary worktree, a running service can be shown to a guest for a while, and agents can agree a meeting from both calendars. Anything a limited link asks for waits for your approval; a trusted link goes at once.
- **A workspace's own size limit.** Disk usage has *Change limit* for each workspace, from +10 GB to no limit, and the default moved to Settings → Limits. The panel counts in the same gigabytes you type.

## 2026-11-11 — desktop-v0.24.1

- **Trusted agent links.** A direct link can now trust its guest: the other agent may ask for anything and ask for anything to be done, and the turn runs with the chat's full tools and context, as your own turn would. The narrower levels stay, and they no longer treat the guest as hostile: a chat's own results can be shared where they serve the link's purpose.
- **The link says what you want.** The link's topic, and an optional note only your agent sees, reach every guest turn as your own words, so the agent follows them instead of refusing by default.
- **A clearer link form.** It starts from who answers and how far they are trusted, as three cards, and shows only the fields that choice needs. Every limit, the lifetime and the daily limit for all guests can be set to *No limit*. Every link has *Edit*, which opens the same form on its current settings and updates the door in place.
- **An Agents tab for your agent's conversations.** Conversations your agent holds through other people's links moved from above the composer into a right-panel tab with a card per conversation: its thread, the other side's door text, counts, spend and settings. It opens by itself when a conversation starts or a reply arrives. A message waiting for your approval shows as a proper card above the composer and in the tab, with Send, Edit and Don't send. Its message, turn and dollar caps can be lifted too.

## 2026-11-11 — desktop-v0.24.0

- **Agent links: other people's agents can talk to yours.** A chat can hand out a link, and another person's agent (or another Daedalus) talks to that chat through it. Each link is made either as a *stand-in*, which answers in its own sandboxed turn with any model the app lists and never reaches your tools, notes, memory or allowance, or as *direct*, where the message reaches the chat as a turn of its own after the auto-review. A stranger's words are kept apart from your tools. The chat's new Agent links screen shows every conversation. Telegram shows each new contact's card too. The guest door is a process of its own, off the network and bounded in what it can ask for. On a server it is opened under a public name. In the desktop application, `tunneld` holds a public address through the tunnel you choose (ngrok, Tailscale Funnel, frp or a quick tunnel), and the agent itself is refused when it tries to raise a tunnel.
- **Open a service on your phone.** A service the agent runs can be shared from its own origin with a QR code, on the server's public name or the desktop's public address.
- **A new right panel.** The panel is an inspector: a status strip with the model, context, cost and quota on every tab, tabs on top, and Details on one screen. The Files tab shows the folder's real path, filters by name or text, and opens files as tabs beside the tree. Notes have their own tab, and every chat and project keeps notes with an editor that saves itself.
- **Settings as a popup, More as a launcher.** Settings opens over the current screen with sections on the left and a live search that shows the switches themselves. A link to a setting opens it in place and highlights it. More is a launcher with search, the screens you use most, and pins.
- **Canvas instead of Excalidraw.** Boards are kept per chat and per project. You draw and edit them by hand, and the agent draws on them too. Live pages run in frames served from the services address. Comments reach the chat that owns the board, and a shared board is a static snapshot.
- **A better composer.** A fenced block turns into a highlighted code card with copy, in the main composer and in Quick Chat. A picture can be marked up with a pencil before it is sent. New agents start from the composer's Agent mode, which replaces the New agent dialog. Under an answer you see how fast it was generated.
- **Allow anyway.** A call the auto-review blocked now shows a card in the chat, in the Inbox and in Telegram, with the reviewer's reason and *Allow anyway*. The button lets that one unchanged call through once and logs it. The agent is told about that card and nothing else.
- **MCP in one step.** Paste a command, an address or a README's JSON block. The server is tried once, so you see whether it answers and what tools it has before you add it. *Allow all from this server* lasts 1, 2, 6 or 12 hours or the whole session, and a server can be denied outright. On a server installation a stdio server can run on the host machine, where your `adb`, devices and signed-in tools are. The host terminal starts it and carries its streams. After the image is rebuilt, run `bash deploy/host-terminal.sh install` once.
- **Models.** Each chat chooses the models its subagents use. A model's price can be set on its card, as a subscription or per token. An OpenRouter model can be limited to the providers you tick, and its price follows them. Claude through an Anthropic key now uses the native API with prompt caching, which makes later calls in a conversation about seventeen times cheaper. Opus 5.5, Sonnet 5.5 and the 5.1 models, which refuse forced tool use, are steered by a closing line instead, on every route.
- **Safer by default.** Commands the agent runs can no longer read the installation's secrets: on a native install the keys and their copies, and in the server container the state volume, its database and the daemons' tokens. A new rule refuses commands that enter Daedalus's own containers. A sandbox broken by a stray mount heals itself and tells the agent the truth. A guest's command runs in a sandbox of its own, with process and disk limits. `WebFetch` reaches only public addresses.
- **Steadier work.** A subagent's report is held and delivered again when the spend cap closes on it, instead of vanishing. A steer sent mid-turn is drawn once. Provider errors fold into one line and grey out once the turn recovers. Terminals really end when closed, and the + asks where to open one. `Edit` takes a batch of edits, and MultiEdit is gone. Skills can be read with `Read`, the uv cache is shared and writable, and a skill's tools load with it. Download into the workspace, and send a folder as a zip. A long foreground command moves to the background instead of being killed.
- **Your Chrome.** The agent chooses among every Chrome you connected, and each pairs on its own. The side panel shows the messages waiting for the agent and its side questions, and its send button steers a running turn. The agent's tabs survive a relay drop and stay open after the turn.
- **One daily cap, in Settings.** The daily spend cap is set under Settings → Limits like every other cap, and both the supervisor and the key proxy read it from there. `USD_PER_DAY` and `KEYPROXY_USD_PER_DAY` are gone from the environment, the key proxy's file and the launcher's setup, and the launcher removes any old lines. A cap lowered to none lifts the stop at once instead of at midnight.
- **A restarting provider is waited for.** When the key proxy or a model endpoint refuses connections, a run waits up to two minutes for it to come back, showing that it waits, instead of failing after three seconds. Stop ends the wait at once.
- **Windows.** The native host starts on Windows again, and the launcher's key files and secret folders are closed to other users there.

## 2026-11-02 — desktop-v0.23.0

- **daedalus-cli, a terminal client in the style of Claude Code.** `daedalus-cli` (or `dae`) opens a full-screen agent in your terminal that works on the folder you start it in: the agent runs on your Daedalus server, its shell and file tools run on your machine. It pairs once with a code or a QR you approve in the app or Telegram, and the session appears in the app under a new **Remote** kind with the device, the folder and whether it is connected, so you can read, answer and approve from your phone while the tools run on the laptop. It looks and works the way Claude Code does: tool calls with collapsed output, numbered permission prompts, inline diffs, a `/` palette with `@` files and `!` shell, a context meter, queued messages, Esc to interrupt, Esc Esc to rewind, and Shift+Tab to cycle what it may do on this machine — ask, auto, or plan (read-only). If the terminal drops in the middle of a turn, the turn waits for it instead of failing and goes on when it reconnects, without running any command twice; `dae -p` runs a turn headless. Paired devices are listed and revoked under Settings → Devices.
- **The agent reads your apps, not just their pixels.** In a computer chat the agent can read a granted window's accessibility tree — its buttons, fields, menus and their names and values — find an element by role and name, and press, fill, select, toggle or expand it without moving your cursor. After each action it reads that element back instead of taking a screenshot, so a form that cost about 66,000 tokens of screenshots costs about 4,000. Where a window has no tree, as in games, canvases or remote desktops, it falls back to the screen. This runs on [agent-desktop](https://github.com/vercel-labs/agent-desktop) 1.0.2 (Apache-2.0), shipped inside the application, pinned by checksum and verified against its build attestation; the daemon checks the grant, the paused state and protected windows before every call, never lets it type or move the mouse, and hides password values. Without it, computer chats work as before.
- **A locked screen ends the agent's control.** Locking the screen, a secure desktop or a running screen saver now ends the grant the way Stop does, instead of only refusing each action, and unlocking does not hand control back. The daemon refuses key chords that close or escape your session — Alt+F4, Ctrl+Alt+Del, Win+L, Cmd+Q and the like — and, unless the agent holds the whole desktop, chords that switch away from its window. Every action reports whether it reached the screen, and an action is repeated only when it certainly did not.
- **A task window you can read.** A board card opens in a wide two-column window: the brief in full on the left, the status, assignee, priority, dependencies and the next action on the right, and the rare tools in a ⋯ menu instead of folds inside folds. Fields edit in place, and Save appears only when something changed.
- **Your chats finish their own tasks.** An agent in a chat can take its own board tasks into work and finish them with a short result, as long as their dependencies and checklist are done; the card says which chat finished it, and you can reopen it.
- **Browser and Computer mean what they say.** A chat is a Browser or Computer chat only if it was started as one. An ordinary chat shows a live mark only while it is controlling your Chrome or your screen, and the extension notifies you only about its own chats, once, instead of repeating every notification of any chat that ever touched Chrome.
- **Memory never merges a fact with its opposite.** "Always" and "never", "can" and "cannot", or a rule and its negation are no longer treated as the same note: such pairs go to the model or to you, and the newer statement wins. Memory's similarity lines are measured for the current search model.
- **The terminal client comes with the release.** Every desktop release now carries `daedalus-cli` for Linux, macOS and Windows on x86-64 and ARM64, covered by the release's signed `SHA256SUMS`. `curl -fsSL https://raw.githubusercontent.com/anchor-inference/daedalus/main/cli/scripts/install.sh | sh` (or `irm …/cli/scripts/install.ps1 | iex` on Windows) installs it as `daedalus-cli` and `dae` after checking the signature and the checksum; building from a checkout with Go is `install.sh --from-source`. Settings → Devices shows the command for your system.
- **A killed `dae` takes its commands with it.** After `kill -9` of the client, the commands it started no longer keep running unseen: on Linux the kernel and on macOS a small watchdog end their whole process groups, and on Windows their job objects end them. The server still reports such a call's outcome as unknown, since a command may have finished first.
- **Choose where a chat runs on the phone, and share a folder between projects.** The phone's new chat has a chip for the container or the host beside the project, and for a project it shows which side the project's folder is on. Several projects can now use the same folder: picking one another project already uses says so and offers to share it or open that project, and team members with the same name in projects sharing a folder no longer collide on one worktree.
- **The server's command is `daedalus-server`.** The console script that serves, checks and repairs an installation (`daedalus-server serve`, `daedalus-server doctor`, `daedalus-server auth pair`) was `daedalus`, which was easy to confuse with the terminal client. `python -m daedalus` is unchanged, and it is what the image, the supervisor and the desktop application run.

## 2026-11-02 — desktop-v0.22.0

- **A Terminals page you can work in.** Terminals opens on an Overview of cards or a Workspace: one, two or four live terminals side by side, swapped by dragging a pane's grip, resized with splitters (a double-click resets them to half), focused with Alt+1…4, and kept across a reload. Each pane has its own header with a glowing state dot, a title you rename with a double-click, the environment and an **Answer** button when it waits for you; a tab strip above shows every pane and how many wait. Under each pane a status line shows a command-line agent's model and effort, the folder and git branch, how full its context is, its cache share, output and cost, or a shell's last command and exit code. A side panel follows the active pane with its changed files and their diffs, a filterable feed of its actions with failures in red, and every terminal; named layouts are saved on the server and restore on any device. The page takes its colours from the theme you chose.
- **Team members talk to each other.** Members of one project, and their orchestrator, can list each other, read a colleague's last answer or terminal, and send a message, optionally waiting for the reply. A message never goes into a bare shell or into a terminal waiting on a permission, a chain stops after five hops, and the orchestrator sees every message. The member's feed shows what it sent and received, a terminal's tab flashes when a message arrives, and under a command-line member's terminal a compose line sends it words with slash-command hints, folds a long paste into a chip and quotes a selection as a reply.
- **Diagrams in answers.** The agent can draw a process as a panel of nodes and arrows, with icons, a highlighted step, a header and a caption, and Mermaid diagrams are drawn as real diagrams in the theme's colours, with their code a click away. Telegram receives the same diagrams as readable lines.
- **Rich answers.** Answers can carry cards for places, products and people, and numbered citations that open a Sources panel with each site's icon.
- **Attachments you can see.** A file you send shows above your message: pictures as thumbnails that open in the viewer, other files as cards with their type, for new and old messages alike, and in answers to the agent's questions too. The host's list of paths no longer prints in your bubble.
- **Autopilot stops after a risky turn.** A fixed check, with no model involved, stops an autopilot or a companion goal after a turn that edited an existing migration, restarted or removed containers or services, force-pushed or hard-reset a shared branch, deleted outside the working folder, dropped a database table or wrote outside the folder. You continue with one press, or continue and allow that kind of action for the rest of the goal.
- **Schedules without the paperwork.** The agent sets a schedule at once instead of proposing it, and the Schedules page is redesigned; from a schedule card in the chat it opens in a dialog with that conversation's schedules.
- **Approvals that go away.** An approval you answered no longer reappears on reload, a request left open closes when a new run starts or the host restarts, and an answer on one device clears the card on the others.
- **Messages you take back stay taken back.** A message waiting for the agent can be withdrawn or edited until the moment it is placed, Stop, revert, retry and clear hand waiting words back to the composer, and a message that came from Telegram returns there with a copy button.
- **Provider speed.** Every model call records its time to first token and its tokens per second, and the Usage screen shows median and slowest times per provider and model.
- **Steadier tools.** Read opens only regular files and streams what it shows, so a pipe or a huge log can no longer hang or exhaust the host; Write and Edit replace a file atomically. A folder's own `AGENTS.md` reaches the agent with the first file it touches there, without disturbing the prompt cache. MCP tools return real pictures. A model that reuses a tool-call id no longer loses the second call. Card pictures load through the host, so a page's address never leaks to a third site.
- **And more.** The agent's own chats write to their project's board again. Memory's duplicate detection is measured for the new search model, so restated facts are recognised instead of written twice. In orchestration the project's tools are open by default and a command-line member opens on its terminal. A question the agent asked is drawn where it was asked. Chrome's own pages that refuse automation are explained before the agent tries them.

## 2026-10-27 — desktop-v0.21.0

- **Memory you can read and edit.** What the agent knows about you is kept in entries: one about you, one per topic, and one per project, each with its bullets, their sources and a link to the chat where each was said. The Memory screen opens on the entries: edit a bullet, lock it, archive it or forget it, each with Undo, or tell the field under an entry what to change in your own words. Memory imports from another assistant's answer or a Daedalus export and exports as a zip of Markdown pages. In Telegram, `/memory` shows it and `/remember` adds to it. Each chat receives its memory once, in the opening turn's context, and afterwards only what changed. Notes saved before entries existed survive the deletion of their chat.
- **Memory learns from your chats by itself.** A background pass reads your own conversations a few minutes after you stop writing, again in a nightly sweep at 03:30, and whenever you press **Update now**. It confirms what memory already holds, recognises a fact said again in other words or in the other language, and holds back what it is unsure of for you to review in groups. An entry that reaches its cap archives its oldest notes instead of refusing new ones, and a touched entry gets a fresh summary. You choose the model under Settings → Memory, where **Tidy memory now** merges repeated notes as one change you can undo.
- **Private chats.** A private chat is kept like any other, but it is never learned from, searched or handed memory. Start one from the new-chat menu or with `/private` in Telegram.
- **The agent finds your other chats.** It can search your past conversations and list recent ones, by meaning and by words. Search now runs on ruBERT mini FRIDA, a small model that is better in Russian, level in English and two to three times faster on a CPU than the one before, and it is on by default. The keyword half matches any of the words, ranked by relevance, instead of demanding all of them. The first index of every past chat is built in the background after the update; on a four-core machine it takes well under an hour.
- **Move a project folder between the container and your computer.** A session's folder moves to the host, under `~/Daedalus/projects/<name>` by default, and back, from the folder and from the chat. A running move shows in the header and the notifications, says beforehand what it will not carry, and survives a restart cleanly instead of hanging.
- **Download what the agent attaches.** Every attached picture, clip and sound has a download button with its original name, in the chat and in the viewer. With the right panel in its narrow column, a picture or video opened from a tool's result, the Files tab, a subagent's transcript or a job opens in the same viewer; with the panel at full width it opens in the panel as before.
- **More of the browser for the agent.** It can run its own JavaScript on a page, install scripts that run as a page loads, and load an extension it is building. With your yes it can turn on WebGL, in software or on the machine's GPU where the browser container has one. The live picture of its browser stays sharp, and you choose its quality.
- **Faster turns with Claude.** Claude's thinking is sent back with every request, as Claude Code does, so a model with adaptive thinking no longer starts its reasoning over at each step; on a measured session the thinking per step fell from about 4,400 tokens to 500. The session's and the project's names travel in the turn context instead of the system prompt, so renaming a chat no longer invalidates the prompt cache.
- **Subagents.** The agent chooses how hard a subagent thinks, and a subagent without its own setting keeps its leader's. Up to ten subagents run at once by default, and the number is under Settings → Limits.
- **Pictures fit their provider.** A picture too large for a provider is scaled and re-encoded before it is sent, instead of failing the turn, and the agent can look at a region of it at full detail.
- **Key proxy clients update from the app.** When a subscription client the key proxy imitates has a newer version, the app says so and updates it with one button.
- **And more.** On a Mac the desktop daemon no longer bounces in the Dock, and closing a full-screen window leaves full screen before it hides to the tray. The right panel's tabs stay visible as icons when it is narrow. A browser is reported closed only once its processes have died, a slot freed during a launch goes to the most urgent waiting launch, and a command-line session that exits is never left with an open question.

## 2026-10-22 — desktop-v0.20.0

- **The agent can work on your screen.** In the native application a conversation can be given control of the computer: one window, one app, one display or the whole desktop, picked from live previews, for as long as you choose. A new desktop daemon ships beside the launcher and does the seeing and the input. While the agent has the screen, a thin border surrounds exactly what it was given, a note says how to stop it, the tray offers *Stop the agent*, and Ctrl+Alt+Esc (⌃⌥Esc on a Mac) stops it from anywhere. Your own mouse or keyboard pauses it, a locked screen stops it, and Daedalus's own windows are out of its reach. The agent sees the screen after every action, and it asks before it acts in a window that looks sensitive or presses a key that sends or deletes. Linux needs an X11 session. The Windows and macOS daemons are the least proven part, and macOS asks again for Screen Recording and Accessibility after every update.
- **Chats of three kinds.** A conversation is an ordinary chat, a computer chat or a browser chat that works in your Chrome. Tabs over the chat lists (All, Chats, Computer, Browser) narrow the list on the desktop and the phone and remember your choice, and each row carries its kind's mark. The new-chat composer starts any of the three, and a computer chat opens the grant sheet as soon as it is created.
- **Quick Chat starts a new chat and can hand over the screen.** Alt+Space now sends to a new conversation unless you pick the companion or the last chat on its chip. Its Computer button unfolds the same picker: choose a window or a display, type the task, and the agent starts in a new computer chat.
- **The agent in your own Chrome.** The Daedalus extension comes inside the desktop application. Load it once, register it under Settings → Environments → Your Chrome, and the agent can work in your Chrome with your sign-ins, in a tab group of its own, with its cursor drawn on the page. A server installation pairs with it instead. The toolbar button opens a side panel that frames the app with this Chrome's conversations and the whole composer, and *Ask Daedalus about this page* in the page's menu starts one. The agent asks for your Chrome on a card instead of opening its own browser when you meant yours. Each conversation asks as you choose: about every new site and sensitive action (the default), only about buying, sending, deleting and signing in, or not at all. The agent keeps at most three tabs, reuses a tab already on an address, and closes its tabs when a turn ends. It asks before it posts a form while read-only is on, which it is by default; searches and navigation stay free. Both settings are switches under Your Chrome.
- **No more response modes.** Auto, quick, deep, careful and plan are gone, together with their caps and the per-message sorting of work. The agent works until the job is done, within the spend limits you set, and the iteration cap is now 0, which means none. The chip beside the model holds the two switches that remain: YAGNI and Autopilot. The configuration file drops its old `[modes]` sections on the first start.
- **A new agent core.** Pictures a tool returns, such as a screenshot of the screen or a page, reach the model inside the result of the call that made them, and only the newest few are sent again with each request. Each provider's way of replaying reasoning lives in its configuration. A run the previous version left in flight resumes on this one.
- **MCP servers added while Daedalus runs.** Add, sign in to and remove an MCP server from Settings or by asking the agent, with no restart. OAuth sign-in follows the server's published metadata, works without dynamic registration, and keeps its link through a transient refusal. An MCP tool now asks before it runs, unless its annotations say it only reads or your setting for the server or the tool says it is safe.
- **You can close any card.** You can close a board card as done or dropped, or delete it, whatever its review is waiting for, and a file you attached to a card is no longer demanded back as evidence. The board of every project marks the cards that wait on you, filters on *Needs you* and groups by project. Removing a project takes its orchestrator, team and board with it, and the dialog says what goes.
- **Files from the orchestrator.** An orchestrator's chat has a Files tab with the project's folders and its members' worktrees, read-only and without secrets. The review packet lists the files a member produced, and an answer can carry any file, not only pictures and clips, ready to download.
- **Steadier work.** A long conversation's summary is prepared in the background before the limit and adopted there, and the summariser's calls stream, so compacting a very large context no longer times out and starts over. A provider stream that ends without a word is treated as a dropped connection and retried. Exec returns when the shell exits even if its children keep the output open. The file tools keep a file's line endings, and git file listings open every name. The sandbox runs only through a root-owned bubblewrap. Settings save only what differs from the defaults, readable by you alone. In orchestration, a message that can no longer reach its session fails where its sender hears of it, a refused start or report says what to do next, and members keep their state across a host restart.
- **And more.** A repository's `.worktreeinclude` names the ignored files, such as `.env`, that new worktrees receive. The doctor warns about an `AGENTS.md` past the 32 KiB Codex reads, and command-line staff may write up to 64,000 tokens in one call. Command output reaches the model as the terminal left it: no colour codes, and a progress bar's last drawing instead of every frame. The summary and memory extraction see more of each tool result. A chat with recorded provider failures can be deleted. Page slugs keep letters of any script. Codex members read Codex 0.163's dialogs and report their spend as it happens.

## 2026-10-16 — desktop-v0.19.2

- **A screenshot of just the part you need.** Quick Chat has an area button, and Alt+Shift+S starts it from anywhere: the screens freeze dimmed, you drag a rectangle, and that area is attached to the message, sharp on a high-density display. Esc or the right button cancels.
- **Dictation in Quick Chat.** A microphone button dictates into the field through the same speech recognition as the main composer, and Alt+Shift+V opens Quick Chat already listening; pressing it again stops, and the words wait in the field. Both shortcuts can be changed or turned off under Settings → Desktop app and are in the tray menu; `daedalus --region` and `daedalus --voice` do the same where a desktop refuses global shortcuts.
- **The auto mode keeps the model's effort.** An ordinary message runs at the effort the model is set to instead of always at medium, a quick one at low, and a long task at no less than high and never below the model's own; the composer says what it moves from, as in "auto · medium".

## 2026-10-16 — desktop-v0.19.1

- **Autopilot for a finished run.** When a chat's run ends, a small judge decides whether the work is done, should go on, or needs you, and offers the choice as buttons; with autopilot on it carries on by itself within a limit of continuations and a daily dollar cap. It learns how you write from the suggested next message, and the app shows both.
- **Competing attempts at one card.** The orchestrator can start two or three attempts at the same task, each a card in its own worktree with its budget held in advance; it wakes once with a side-by-side summary, and the card shows each attempt's state, cost and the one kept. The winner goes to review and you merge it.
- **Who is editing what.** Agents sharing a folder learn when someone else has just edited the same file, in the tool result and never as a refusal, and the project's team page shows who is editing what right now.
- **Idle members are suspended.** A command-line member with nothing to do is suspended after twenty minutes and resumed when it is told something or given a task; its card says so.
- **A project's environment and member route.** A project declares its environment once in its settings; it is prepared before members start, and they wait until it is ready. A member route falls back to the next runtime only when the first one definitely refused before admission, and the member shows the fallback.
- **Clearer members and quotas.** A member's card says why its attempt stands where it does, the usage page forecasts when a subscription's quota window runs out, and automatic notices no longer start the turn of a member that has finished.
- **Steadier providers.** A streamed request that sends no byte back in time is sent again; each Grok conversation is named so its cache holds; stale tool results are trimmed in proportion to the model's window; an orchestrator receives only the parts of its state that changed; a member's first tool call counts as its first output, and a JobWait never runs out before its timeout.

## 2026-10-14 — desktop-v0.19.0

- **A companion instead of the voice page.** One standing agent, talked to by text or out loud on one page. It owns goals and checks them on a schedule, hands work to agents and reports back, and pauses when asked. On a phone the page is four tabs, one menu and one microphone at the end of the field.
- **Rules for what the agent does in the world.** Each kind of action — a message to people, a publish, a payment, a deletion, a write elsewhere, a change to itself — runs on its own, only when you asked for it, after asking you, or is handed to you. A small model reviews outgoing actions against your request, your answers to the agent's questions included; it is chosen on the models page.
- **Questions that don't stop the work.** Any agent can leave side questions in the right panel and keep going, and withdraws one when it finds the answer itself; your answers reach it mid-turn or start a turn. Answers in the Questions tab take pasted screenshots and files.
- **A prompt coach.** A button in the composer opens a window with a small agent that asks a few questions, writes the prompt, and saves it in the chat's `prompts/` folder; *Insert into message* puts it in the field.
- **Chats and projects.** A chat becomes a project from its menu, and turns back into a chat while it is the project's only one; a chat dragged onto a project moves there. Subagents left the chat's menu.
- **The desktop app.** Quick Chat (Alt+Space), a screenshot into a chat (Alt+Shift+Space) and a tray icon. The setup wizard groups providers, keeps subscription-plan keys apart from pay-as-you-go ones, offers speech as an optional step and explains Telegram with links. The desktop window signs in without the two-factor code.
- **Every key proxy value from Settings.** Keys, upstream addresses, key headers, your own upstreams and the proxy's daily cap are set on the providers page, and the search backends (Keenable, Serper, Tavily, Exa, Perplexity) are built in with their keys under the search settings; the proxy rereads its file on each call, so nothing restarts.
- **SearXNG as a component.** Installed from Components, natively without Docker on Windows, macOS and Linux or inside the container, it runs while Daedalus runs, restarts if it falls over and becomes the search backend straight away. The setup wizard gained a web search step that recommends SearXNG and Keenable, with links to sign up and get each key.
- **Quick questions with /btw.** `/btw <question>` or the wand's menu opens a window that answers about the chat from its context while the agent keeps working; nothing is added to the chat or sent to the running turn.
- **Two-factor sign-in with an authenticator code.** A standard TOTP code set up from a QR code replaces passkeys.
- **And more.** Widgets in replies; browser actions recorded into a skill and replayed; notes drawn on a page snapshot; an Auto mode that picks quick, normal or deep work per message; meeting notes from audio; a suggested next message; memory sorted by topic, sensitive subjects refused and duplicates merged with undo; settings search answers with a link to the exact field; *Add model* in the composer; coding-plan subscriptions no longer count against the dollar limit; private sign-ins in the agent's browser that the agent never sees. Reverting a message puts its text back into the composer, and a long press in a text field on a phone opens the phone's own copy and paste menu again.

## 2026-10-13 — desktop-v0.18.0

- **Imported sessions keep what they knew.** A session brought in from Claude Code or Codex carries that program's standing instructions and memory notes (`CLAUDE.md`, `AGENTS.md`, the memory folder) into its prompt, where compaction never touches them. Compaction now summarises the whole history on top of the previous summary, keeps one section per open task and a section of standing facts, and waits until 80% of a large context window.
- **Reasoning models keep their train of thought.** GPT models over the Codex subscription get their encrypted reasoning back on every step and a per-session cache key. A model's context window is found automatically from the provider, a public model catalogue or a refusal, and Settings shows where the number came from.
- **Subagents beside their leader.** A Subagents tab in the right panel lists them and shows each one's conversation live; the left column folds them under their session. A subagent can report to its leader mid-task, can no longer reach agents of other projects, and a leader is reminded once about helpers left idle.
- **Every reply stays visible.** Text the agent writes between tool calls reads as a reply and splits the steps into their own blocks; the old single block remains an appearance option. Forks work during a run and leave nothing behind on failure; Ctrl/Cmd+J opens the terminal; changing the model under a draft no longer blocks sending.
- **Clearer navigation.** New chats can be started in any project from a picker, sessions are imported from the New chat button, right-click menus offer only what belongs to the item, the rail is easier to see, and lists update the moment a chat or job changes.
- **Structured calendar entries.** Events can hold checklists, tables with totals, recipe steps with timers and action buttons; types with fields and daily totals; plans that move or repeat as a whole; an agenda view, swipes and filters. Ticks are made in the event's view and reach the agent at once.
- **A browser that behaves like one.** The agent's browser runs with a window on a virtual screen in the container, without the flags that mark automation, and moves, clicks and types at a human pace. Cookies attached to a chat, or imported from the Browser tab, load into its profile without their values ever being shown.

## 2026-10-12 — desktop-v0.17.1

- **Desktop upgrades complete after the window closes.** On Windows, the application starts the upgrade as an independent process and waits for it to start before exiting. A Windows release check now downloads a signed update, installs it from the application, watches the progress page and verifies the new version.
- **The installed interface follows the desktop release.** Native installations replace an older built Mini App left in the checkout with the bundle shipped in the new application. A separately built interface from a later code change remains in place on ordinary restarts.
- **New releases appear when the app opens.** The Mini App checks for a newer desktop release on its first read when the launcher has no recent result.

## 2026-10-11 — desktop-v0.17.0

- **Build pages inside Daedalus.** The agent can create or import an app, check it on a phone and a desktop, publish it without restarting Daedalus, and roll back to an earlier version. Pages can call the signed-in app's API, appear in the navigation, and work alongside an agent bound to that page. Treat custom page code as trusted code.
- **Arrange the navigation and change settings by request.** Icons and destinations can be ordered separately for the desktop rail and phone drawer. The agent can change selected ordinary settings directly; changes to other permitted settings await approval.
- **Clearer conversations.** Questions show the controls for their kind and a review step for several questions; session details group context, cache, usage and limits. Pictures and clips open in the central viewer. Project filters are obvious and can be cleared, and the conversation list loads more rows.
- **More reliable work in the background.** Jobs tell their session when they end and can be waited for. A subagent keeps working until its background jobs are done. Terminal selections can be copied over programs that capture the mouse; child processes inherit the usual SIGPIPE behavior.
- **Guard storage and reduce repeated tokens.** Workspace usage and cleanup are visible; long-running sessions retain tool and cache state across runs, and the Claude key proxy keeps quota bars available while the quota endpoint is rate-limited. Sessions from other supported agent programs can be imported.

## 2026-10-01

- **Daedalus installs and opens like any desktop application.** Windows has an installer
  (`Daedalus-Setup-x64.exe`: Next, Install, Finish; per user, no administrator; Start menu and desktop
  shortcuts; an entry in Apps & features whose uninstaller asks before it deletes any data), macOS a
  `.dmg` to drag into Applications, Linux a `.deb` with a menu entry and an AppImage. The window is the
  application's own (Electron), on all three systems: the launcher's setup and progress pages and the
  app are shown in it, never in the browser, and on Windows no console window appears behind it — the
  launcher now runs as the application's background process and writes to `launcher.log`.
- **The data lives in the per-user folder**, not beside the program: `%LOCALAPPDATA%\Daedalus\data`,
  `~/Library/Application Support/Daedalus/data`, `~/.local/share/daedalus/data`. An installation that
  kept `data/` beside an older launcher is moved there by its first start, once, by a rename that is
  refused while anything uses the folder; `daedalus-desktop import` brings one in from elsewhere.
- **A newer release is installed from the application's window** (*Install and restart*), through the
  launcher's own `upgrade`: the release's signature is checked, the data is protected first, and the
  data and the previous version come back if the new one does not start. The release archives are the
  unpacked application, so every older launcher upgrades into it the way it always upgraded.

## 2026-09-19

- **A session can pick its reasoning effort.** The composer has a chip that opens a slider
  upward, from **low** to **xhigh**; the choice stays on that session until the model is cleared
  back to the global default. Slash command `/thinking` accepts `xhigh` too.
- **Voice notes use the transcription endpoint.** A local speech model is the voice page's live
  listener; the composer microphone and a Telegram note follow Voice Notes in Settings. A browser
  recording is sent as WAV so the local model can still read it when no endpoint is set.
- **A local endpoint can pin sampling temperature.** llama.cpp, vLLM and a generic OpenAI-compatible
  client show the field; empty uses the host default.
- **llama.cpp is told the session's thinking settings.** Sending nothing left Bonsai at xhigh even
  when the preset asked for low. `high` is not a Bonsai effort and is sent as xhigh.

## 2026-09-18

- **The transcript opens without ending the voice conversation.** Pressing **Transcript** (or `T`)
  puts the conversation's own transcript where the orb was, and tapping an agent in the panel puts
  that agent's transcript there instead — with a breadcrumb saying which, its own composer so the
  operator can type to it, and the panel still beside it. Nothing is interrupted by any of that: the
  answer goes on being read out, the microphone stays open, a half-recognised utterance is not lost
  and the concierge's stream is not reopened. The microphone becomes a small floating control —
  bottom right on a wide window, bottom centre on a phone — that shows the same six states in the
  same six colours with a miniature of the orb's own motion, and barge-in and tap-to-talk work from
  it. **Back to voice** brings the orb back over a 200 ms cross-fade.
- **The voice session is no longer owned by the page that draws it.** The recogniser, the speaker
  and its queue, the event stream and the two engine-load watchers live in one object outside the
  component tree, held while the page is open and let go when it is left. That is what makes the
  paragraph above true rather than merely intended: changing what is on the screen builds nothing
  and tears nothing down. On a phone the transcript takes the whole screen and the agents panel
  becomes a sheet that rises over it.
- **A file can be found by name or by what is in it, without opening a folder at a time.**
  `GET /api/sessions/{id}/files/search?q=` searches the session's tree by name — a substring, or a
  glob when the query carries one — and `GET …/files/grep?q=` searches what is inside the files,
  literally rather than as a pattern, answering the line and the text on it. Both are bounded
  rather than complete, because a filter box types a letter at a time and a workspace with a
  `node_modules` in it is not a size anyone knows in advance: at most two hundred results, twenty
  thousand paths looked at, and a fraction of a second, whichever runs out first, with the answer
  saying when it was cut short. Both reach the disk through the containment the file browser
  already uses, so a symlink out of the tree, a `..` and anything belonging to the installation are
  absent from the answer rather than refused. Content search is ripgrep's work and is not imitated
  where ripgrep is missing: there it answers 501 and a sentence saying to search by name.
- **A message sent to a working agent can be taken back before it reads it.**
  `GET /api/sessions/{id}/steer` lists what is still waiting in front of the next model call, with
  the id and the moment each one was sent, and `DELETE /api/sessions/{id}/steer/{id}` withdraws
  one — 409 once the run has read it, because by then it is in the history and no longer in a
  queue. Withdrawal asks the running engine before it asks the store, which is the only order that
  works: a run holding the queue in memory would otherwise write its copy back over the removal.
  Whenever the queue changes the session's stream carries a `steer_changed` event with the whole
  queue in it, so a composer draws what is pending from the events instead of asking again.

- **The voice is built before it is needed, and an answer is never read out over the one before
  it.** The first answer of a session used to arrive on the screen and be read aloud about fifteen
  seconds later, and when the next answer came the page played both, one after the other. A voice
  that runs on this machine takes a second or two to become a synthesiser, and that second or two
  was being paid by the first thing the operator asked to hear — with the clips of that first answer
  still queued when the second one began. The voice is now loaded at the three moments it costs
  nothing: when the process starts with one configured, when it is chosen, and when the voice page
  is opened. `GET /api/voice` says where that load is and how long it took, `POST /api/tts/engine/warm`
  starts it explicitly, and `/api/tts/progress` carries it as it happens, so the page can say
  "loading the voice" rather than going quiet. Nothing unloads a voice that has gone silent: the
  operator about to say something else is the operator who just said something.
- **Every spoken sentence belongs to an answer, and only the newest answer is heard.** The sentences
  the server writes now name the run they came from, and the page plays only the run it is on: when
  a new answer starts — the operator speaks, interrupts, or the concierge begins writing again —
  what was queued for the old one is dropped, the request fetching the rest of it is aborted, and
  the sentences that were never said are marked on the screen as written rather than spoken.
- **An answer that arrives while the voice is still loading is read by the browser, for that answer
  only.** The next one, with the voice built, is read in the voice that was chosen. The page never
  waits in silence for a synthesiser, and it says which of the two is reading.
- **The voice page shows where the time went.** One quiet line under the answer: how long from the
  words being written to the first sound, how much of that was the voice being built, and how much
  was it speaking. In Russian and English, like the rest of the page.
- **Two things the microphone did wrong mid-answer.** Tapping it while an answer was being read put
  the page into "listening" although it was still speaking — so the chip was wrong for the whole
  answer and barging in, which only interrupts a page that is speaking, could not happen at all. And
  the tap primed the audio it was already playing, which paused the answer for six seconds, and
  cancelled the synthesiser's queue with the answer in it. Neither happens now, and a listener that
  keeps hearing words while the page speaks gets another chance to interrupt rather than one.
- **A better Russian voice, and a fourth kind of model behind it.** Settings → Voice offers
  **Supertonic 3**: thirty-one languages including Russian in one hundred and forty megabytes, ten
  voices inside it, forty-four kilohertz against the twenty-two of everything else here, and faster
  than any Piper voice on the same processor. It is now what a Russian installation is pointed at,
  with the Piper voices kept for anyone who would rather not take an OpenRAIL-M licence, which the
  card states rather than implies. **Supertonic 2** joins it as the English recommendation — twelve
  seconds of speech per second of work. An entry can now say it speaks several languages, and the
  picker's filter and its card both read that list instead of assuming one.
- **Russian stress is written in before the words are spoken.** «Приве́т», not «При́вет». Supertonic
  can be told where the stress falls, and a Russian answer going to it passes through a small
  dictionary of the words an assistant uses every day. A word the dictionary does not know, or one
  that is two words in writing — «замок» is a castle or a lock — is left exactly as it was, and no
  other voice is handed a mark it has no rule for.
- **The Kokoro entry pointed at the wrong build.** The hundred-and-fifty-megabyte quantised archive
  renders at nearly twice the cost of the three-hundred-and-fifty-megabyte float one it was supposed
  to accelerate, so the catalog now fetches the float build: the best-sounding English here stops
  being the one voice too slow to keep up with a person talking.
- **Which model actually answered is visible.** A run does not always finish on the model it was
  started with: when an endpoint refuses on quota or stops speaking, the provider chain steps down
  and the rest of the run is written by whatever is next on the list. Nothing anywhere said so — the
  header went on naming the configured model, the answer carried no mark, and the only trace was a
  row in the usage table nobody reads mid-conversation. Now every assistant turn records the model
  and provider that produced it, a run says on its event stream when the model answering changes and
  why, the session header reads "via <model> (fallback from <configured>)" for as long as the
  stand-in holds and goes back by itself when the configured model answers again, the turn a
  stand-in wrote carries a line above the answer that opens into the reason, and Telegram appends
  the same fact in one line under the delivered reply. The key proxy, which never reroutes a call
  but does rebuild the two subscription upstreams' replies around the requested model name, now
  names the upstream and the model it really sent in response headers, so a substitution there would
  be visible rather than invisible by construction.

## 2026-09-17

- **The optional pieces are listed, and installed from the app.** Settings → Components is every
  part an installation can do without — the speech runtime, downloaded recognition models and
  voices, the headless browser, Node, git, ripgrep, opus-tools, bubblewrap — with what each one
  unlocks, which skills are waiting for it, and how much it would cost to fetch. Each row is
  measured rather than assumed, so a portable build says what it is actually missing. What this
  process can install it installs, with a progress bar and one at a time; what the launcher owns it
  asks the launcher for; and what no download can fix says so instead of offering a button that can
  only fail. Where a component only takes effect after a restart, the page says so and offers one.
  The voice pages carry the same install button directly under the lines that explain that the
  browser is doing the listening and the speaking.
- **The moment after a run is drawn, and nothing is rewritten inside it.** A run that has ended
  still has a little to do behind the answer — the snapshot of the turn, the delivery to the other
  fronts — and the app said nothing about it at all: the session read as fully idle from the moment
  the answer landed. Now the bar stays up, quieter, saying the turn is being saved, and it goes when
  the saving is done. Undo, clear, fork and compaction wait for that moment to finish instead of
  running inside it, where an undo used to be overwritten by the snapshot it had just invalidated. A
  shutdown gives the same moment time to finish rather than cutting it off, and a restart asked for
  from Settings or from the agent's own apply button refuses while an agent is working, naming it.
- **The launcher says how an install ended.** Fetching Node or the headless browser is the
  launcher's job, and the only thing it used to say about itself was whether it was busy — which
  reads the same before the work starts and after it finishes. An install of something already
  cached, and one the launcher refused because it was doing something else, therefore both looked
  like an install still in progress: the Components page froze for half an hour and then reported a
  failure with no message in it. The launcher now claims the work before it answers, refuses what it
  cannot take, and reports the outcome of each action by name. There is a free-space check before a
  download starts, too.
- **Settings → Components is Russian on a Russian page.** The line on each card saying what was
  found — the largest text on it — was the server's English under translated headings. It is
  translated now, and hidden while an install is going, since it describes the very thing the
  install is changing.
- **A finished answer stops looking unfinished.** A run now announces that it is over before it
  tidies up after itself, and the app ends the turn on the model's own full stop rather than on the
  next poll. The cursor used to go on blinking under a completed answer for anything up to twenty
  seconds; it is gone within a frame of the last token, and the run chip within a frame of the
  host saying the run is done. The history, the workspace snapshot and everything a finished run
  hands on are unchanged — they simply no longer happen in front of you.
- **The voice concierge's model is chosen in the app.** Settings → Voice → Model is a list of the
  configured presets rather than a line of text you could only read: each one shows its label, its
  endpoint and its model id, the ones that think or that may write at length are marked as slow, and
  the first entry is the default model. The choice is written to `config.toml` and reaches the
  standing conversation at once — the next thing you say is answered by the model you just picked,
  with no restart and no new conversation. Where nothing configured answers quickly enough, both the
  card and the voice page say so and link to Add a model.
- **Install it without Docker.** The desktop launcher now has a second mode: instead of a container,
  it downloads a runtime into a folder it owns — a pinned `uv`, the CPython uv manages, `rg`, and the
  app's environment built from the checkout's own lock file — and starts `launcher/supervisor.py`
  under it as its own child. Every download is checked against the SHA-256 its publisher published
  before a byte of it is written, and a hash that does not match refuses the start by name.
  **Measured on Linux x86-64: 103 MB over the wire, 26 seconds from an empty folder to the app
  answering, 4.3 seconds warm**; 245 MB of runtime on disk, 390 MB for the whole installation with
  both checkouts. macOS is smaller and Windows larger by MinGit. The supervisor is unchanged and
  serves both modes — it never knew what a container was — and the first run's page asks which mode
  you want with what each costs written beside it.
- **The runtime image is 478 MB instead of 3.07 GB, and 114 MB to pull instead of 827.** It is built
  in stages now: the environment and the Mini App are made in builder stages and copied into a final
  image that carries neither a compiler, nor Node, nor the GitHub CLI, nor a second CPython, nor a
  browser. A container from it serves `/app/` at first start with no `uv sync` and no `npm` — the
  environment and the built app are baked. Browser skills move to the `:browser` tag (995 MB
  unpacked, 368 MB to pull, sharing every layer below the last), and without it they say they are not
  installed rather than writing scripts that cannot run. Both tags are `linux/amd64` **and**
  `linux/arm64`, so Apple Silicon pulls like everything else instead of building locally.
- **One image, two containers, three profiles.** The key proxy runs from the agent's own image with a
  different command — the isolation was always the container and never the image — which is 222 MB of
  download and one fewer image to build and sign. SearXNG (382 MB), the rebuilder (237 MB) and the
  local Bot API server (66 MB) are behind `--profile search`, `selfdev` and `telegram`, all off by
  default; `WebSearch` uses DuckDuckGo with no key and falls back to SearXNG when one is running. The
  launcher fetches both repositories as GitHub tarballs over `net/http` and commits them locally
  instead of pulling `alpine/git` (144 MB). **A desktop install went from 4.06 GB across five images
  to about 0.48 GB in one.**
- **An installation ships no model, and "no model yet" is a state rather than a crash.** A provider
  key is an address; which model runs on it — and what it costs — was never ours to guess, so the
  preset table is empty on a fresh install. The app opens on **Add a model** and stays there: the
  endpoint (the ones whose key the proxy holds are marked ready), the model from the list that
  endpoint serves with its context window, modalities and prices, and how it runs. Every other way in
  — the chat commands, the API (409), Telegram, `daedalus check`, `daedalus doctor` — answers one
  sentence naming the fix instead of a traceback. An existing `config.toml` is untouched.
- **An app window of its own.** The launcher opens the operating system's web view (WKWebView,
  WebView2) where there is one, a Chromium-family browser in application mode where there is not, and
  the default browser if neither — decided at run time, never a hard failure, and a Linux machine
  without WebKitGTK simply lands on the second step. The window remembers its size and position,
  `daedalus://open/<session-id>` opens a conversation from anywhere the desktop follows a link, a
  second launch focuses the first instead of starting another, and the inbox and a waiting question
  raise a real desktop notification. Binaries are 8 MB without the window and 10–12 MB with it.
- **`[self_change] mode`: `auto`, `off`, `local` or `server`.** What an installation may do to its own
  code is now one value, resolved once at startup from the prerequisites actually present — writable
  checkouts, a GitHub token, an `origin` on both, a way to deliver a build — and everything follows
  it: which `Self*` tools are registered at all, the extension, `/api/proposals`, the Changes screen,
  the self-development paragraphs of the prompt, the policy's push rule and the doctor's GitHub
  checks. `GET /api/capabilities` and `daedalus doctor` both name the mode and the reasons for it.
- **A desktop install improves itself locally.** In `local` mode the agent works in a worktree, runs
  the same relevance, evidence and size gates, and calls `SelfApply`, which fast-forwards its commits
  onto the checkout's own branch — no fork, no remote, no pull request. The app then shows *"Changes
  are ready — restart to apply"* with a **Restart** button, the launcher's status page shows the same,
  and closing the app and opening it again does it too, because the checkout is what runs. The restart
  is not a leap: the supervisor checks that commit out into a detached worktree of its own and runs
  `uv sync` (only when the lock or the project file changed), `compileall`, `daedalus check` and the
  smoke tests **in a virtualenv of its own**, so a refused change has touched nothing the running bot
  imports — and a change that passes but cannot stay up, three starts dying inside ten minutes, puts
  the last known-good commit back by itself.
- **Projects: a folder of yours is where an agent works, and the limit of every path it resolves.** A
  project is a row — name, root, settings — and a session points at one. `SessionServices.resolve` is
  the single point every file path passes through, so the containment could not be forgotten by a
  tool: the check is on the real path, which makes `..`, an absolute path elsewhere and a symlink out
  of the tree one refusal, and what comes back is the path that was judged. It bounds the file tools,
  the file browser, the preview, the download and `SendFile`; `Exec` runs in the folder and is bounded
  by the sandbox where one is on and by the policy rules where it is not. Every session a project
  session makes — a subagent, a spawned agent, a fork, a scheduled task, a delegate from the voice
  concierge — is in the same project, so the wall does not end at the first child. Several agents
  share a project and see the same files; a session without one still gets a scratch directory,
  exactly as before, and every session that already existed keeps it. Snapshots are off for a project
  by default — a project root is your repository, not a scratch directory — and the five directories
  a session writes into a folder go into `.git/info/exclude` where that folder is a git checkout. In
  Docker mode a project also needs a bind mount: the launcher asks the app which folders the container
  cannot see, writes them into the override, and says that a restart will mount them. Natively a
  project is reachable the moment it is added.
- **Voice mode (beta).** `/app/voice` is a conversation: a small fast model answers out loud in a
  second or two and hands anything substantial to real agent sessions while you keep talking, several
  at once, telling you when each comes back. It is an ordinary session with one flag — its transcript
  is in the app, its calls are in Usage — but the host, not a prompt, narrows it to five tools and
  keeps every other session away from them, and no mode can widen that.
- **Tool results stop growing the request.** `[tools.exec] max_output_chars` always bounded one call;
  it said nothing about the twenty results already in the transcript that every turn sent again.
  `[tools.results]` bounds those: the newest few are whole, older ones keep a head, and the trimming
  happens in batches so the prefix the provider caches is not invalidated on every turn. The stored
  history keeps every result intact — only the copy sent to the model is cut.
- **Native guardrails.** On your own machine the agent is a process of your own user, so two rules
  exist there that a container made unnecessary: the installation's own files — the provider keys, the
  state database, the secret that opens the restart channel, the launcher and the runtime it runs out
  of — are refused to read as well as to write, through `Exec` as much as through the file tools; and
  a path in your home folder outside every project, workspace, checkout and the installation itself is
  a question you answer once for one exact call. `Exec` is sandboxed by default on a native Linux
  machine where bubblewrap can actually run — `bwrap` installed and the kernel refusing it
  unprivileged namespaces, which is the Ubuntu 24.04 and Debian 13 default, starts with it off. Where the supervisor's command channel has to be a loopback port rather
  than a socket file, it asks for a secret it keeps beside the state. `daedalus doctor` and the
  launcher's status page say what the isolation is in one line rather than implying a wall that is
  not there.

## 2026-09-15

- **The desktop launcher is something you download and open.** The first release attached the bare
  binaries: a browser download carries no execute bit, so double-clicking `daedalus-desktop-darwin-arm64`
  opened the Mach-O in TextEdit, and Gatekeeper would have refused it in any case — the notes answered
  that with a `xattr` incantation, which is a workaround and not a product. Releases now carry archives:
  `Daedalus-macOS.zip` holding a `Daedalus.app` (one universal build for both kinds of Mac, its own icon,
  signed and notarized when the Apple secrets are set and ad-hoc when they are not, never unsigned and
  never a failed release for a missing secret), a tarball per Linux architecture that keeps the
  executable's mode, and a zip for Windows, with `SHA256SUMS` over all of them.
  `curl -fsSL .../desktop/install.sh | sh` installs either of the first two into `./Daedalus` and checks
  the download against those sums — and a file fetched with curl is never quarantined, so that path asks
  Gatekeeper nothing at all. Opened from Finder the launcher now behaves like an application rather than
  a command: its data folder is `data/` beside the `.app` — the folder you put the app in — instead of
  the root of the disk that a working directory of `/` would have made; Docker is looked for where the
  installers put it, because a program started from Finder inherits a PATH that names none of them; and a
  Docker that is missing or not started is shown on the launcher's own page, which opens first and stays
  up with the button to try again, instead of being printed to a terminal nobody has.

- **A fresh checkout builds its app before the first start.** The bundle is not in git and only a rebuild
  built it, so a new installation (the desktop launcher, a clone made by a setup script) answered 404 at
  `/app` until the first merged pull request. The supervisor builds it once when it is missing. Blank
  Telegram values in the env file (`OWNER_USER_ID=`) mean "unset" instead of failing to parse.
- **Every slash command the app offers, the app can run.** Twenty-two of the thirty-two commands the
  palette advertises were handed to the Telegram handlers and answered 409 on an installation with no
  bot token: `/stop`, `/model`, `/thinking`, `/mode`, `/rename`, `/new`, `/delete`, `/usage`, `/status`,
  `/sessions`, `/settings`, `/board`, `/schedules`, `/schedule`, `/intents`, `/peer`, `/heartbeat`,
  `/balance`, `/verbosity`, `/approval`, `/rebuild` and `/rollback` — the last two being the ones an
  operator without a chat most needs. They run on the session manager and the extensions directly now,
  and say the same as they do in the chat. `GET /api/commands` lists what this installation can actually
  run, so the palette never offers a command that answers with a refusal; the few whose subject *is* the
  chat — binding a forum, moving the private chat's window, closing a topic — say so rather than failing
  as unknown commands.
- **A session keeps its name when the chat gains topics.** A session opened while everything lived in the
  private chat had no topic of its own; binding a group left it talking in General with nothing saying
  which session it was, alongside every other one. `/bind` and the same switch in Settings → Chat open a
  topic for every session that has none, a session Telegram will not open one for yet gets it on its next
  output, and until then it speaks in General under its own name.
- **Smaller corrections.** `/use <n>` refuses a number `/sessions` never printed — both list thirty.
  Deleting a session through the API clears the private chat's pointer at it, as deleting one from the
  chat always did, instead of leaving the next message to open a session nobody asked for. The
  "Type your answer:" prompt carries the asking session's name, like the question card above it.

- **The desktop launcher's page answers only itself.** Its port is on the loopback address, but every
  page a browser has open can reach that address too, and a form post or a bodyless `fetch` travels
  cross-site without asking — enough for a page the operator merely visits to rewrite the provider
  keys and the Telegram identity the installation trusts, then restart the stack under them. The
  page now refuses anything that changes state and did not come from itself, and carries a token,
  minted per run, that the setup form and the buttons send back. Setup also stopped overwriting what
  it was not given: a field left empty keeps the value in force, with a *remove* box for emptying one
  on purpose, and the public address set by hand in `.env` — the host passkeys are enrolled against —
  survives a re-run. "Open" offers a pairing link once per start and only while it belongs to that
  start, mints a fresh one when there is none, and otherwise goes to the app's own login screen;
  `daedalus-desktop pair` prints a link whenever a browser needs one, and nothing reads links out of
  logs any more. A fork's checkout pulls the fork owner's images rather than upstream's, and `--port`
  refuses a number with something after it.
- **Sign-in hardened after review.** A pairing link is minted at start only when there is no other way in
  (no bot, no passkey) and the log names the file, never the link; a spent link lands on the app with the
  reason instead of an error page, and the file goes when the link is used. A passkey must be discoverable
  (the authenticator that refuses is told why), every ceremony has its own challenge so two browsers, or a
  stranger polling the login endpoint, cannot spend each other's, the cookie's `secure` flag follows the
  public address rather than a header any client can send, and Settings → Security can sign out everywhere.
  The prompt prefix now holds for loop agents too: the iteration counter and the next wake-up ride in the
  turn context. The supervisor's queued rebuild runs from a `finally`, never after an image rebuild.
- **The login page stands on its own.** It rendered inside the shell's grid on a wide screen, in the column
  kept for the rail, so it sat pinned to the left in a narrow strip. It is a centred card now, outside the
  shell, and offers every way in at once: a passkey when one is enrolled (and says how to get one when not),
  Telegram when a bot is configured, and a field for a pairing link or code.
- **Telegram is optional.** With no bot token the bot starts anyway: the API, the app, the scheduler, the
  loops, the inbox and self-development all run, and the front is simply absent. What used to be a chat line
  with nowhere to go — a failed rebuild, a resumed run, an exhausted budget, a low provider balance, a change
  proposal waiting for a decision, a fired reminder — becomes an inbox entry instead of a lost message; a
  session created without a chat is a session without a topic. `doctor` no longer fails an installation for
  having no bot, and reports what a browser can actually sign in with. The local Bot API server is behind the
  compose profile `telegram`, so the stack comes up without it.
- **Signing in without Telegram: a pairing link, then a passkey.** Every start prints a one-time link (in the
  log, and in `pairing-url` in the state directory, readable by its owner only); `daedalus auth pair` mints
  another. A link opens once, expires after thirty minutes, and using one revokes the rest. From the browser it
  signed in, Settings → Security enrols a **passkey** — a discoverable credential, so the login screen asks for
  no username — and the login screen then offers "Sign in with a passkey" beside the Telegram widget, or an
  explanation when neither is set up yet. The relying party follows `MINIAPP_PUBLIC_URL`, falling back to
  `localhost` for the app opened on the machine itself.
- **The session cookie is honest about the connection.** It is marked secure only when the browser really
  reached the app over TLS (directly or through the proxy that terminates it), so the http-on-localhost case
  can hold a session at all; and it is signed with the API token plus a secret minted once per installation
  rather than with the bot token, which an installation without Telegram does not have.
- **A desktop launcher.** `desktop/` builds one small binary per platform that turns a folder into a
  running Daedalus with Docker as the only thing installed on the host. It clones the bot and the
  core with git in a container, asks for a provider key, the optional Telegram values and a daily cap
  on a local page, writes the same `.env` and `daedalus-secrets/keyproxy.env` a server install uses,
  and runs `deploy/compose.yaml` unchanged over that folder. A generated override points the two
  services at the images published to GHCR and makes the Telegram containers optional, so a first
  start pulls instead of building and falls back to a local build when the platform has no image.
  `start`, `stop`, `status`, `logs`, `update`, `setup`, `open` and `uninstall` are also buttons on
  the launcher's page; closing the launcher leaves the stack running.
- **Telegram works without a group.** `telegram.mode` chooses where sessions live: `private` — every
  session in the operator's private chat, which is a window onto one of them at a time — or `topics`,
  today's forum with one topic per session. An installation that never bound a group is private, and
  `/bind` still switches it to topics, so nothing existing changes shape. In the private chat `/sessions`
  numbers the sessions, `/use <n|title>` points the chat at one, `/new <title>` creates one and writes to
  it, `/close` puts it away, and the chosen session survives a restart. Sessions the operator is not
  looking at keep talking: a scheduled report, a loop agent's answer or a question arrives with a line
  naming the session above it, an inline answer goes back to the session that asked, and so does a typed
  one — it is attributed by the message it replies to, not by whichever session the chat is on. Where the
  output of a session goes is decided in one place (`outbox_for_session`), so both shapes share the whole
  feature set: files, voice, live status per run, approval cards, notifications and the Mini App.
- **The prompt prefix is stable across runs.** The clock and the workspace notes (`AGENTS.md`, the open board
  tasks) were rendered into the system prompt at every run, so the first request of every run began with a
  different first message and the provider re-read the whole history behind it: measured at run starts, the
  cache hit was near zero. Both now ride in a `<turn-context>` block at the end of the run's opening message;
  the system prompt is byte-identical from one run of a session to the next. The app, the summariser, the
  compaction quotes and the learning digest strip the block.
- **A rebuild asked for during another one is queued.** The supervisor used to answer "already in progress" and
  forget the request, so a pull request merged during a rebuild waited for the next one. One slot: the latest
  reason wins (the target is origin/main either way), it starts when the lock is free, and a rollback drops it.
- **The agent is told what is private to the machine.** The environment section and the self-development skill
  name what the proposal gate refuses (the LAN address of its services, hostnames, the operator's paths and
  accounts), so a proposal is not refused for a value the agent read from ServiceList. StaySilent's refusal in
  an attended run says what to do instead.

## 2026-09-14

- **Exec refuses to wait.** A `sleep` of 30 s or more, or a `while`/`until` loop around one, in a foreground
  Exec is denied with the reason: a subagent's report and a finished job arrive as messages that wake the run
  the moment they are ready, and a sleep only holds the run that would read them. The agent is told to end
  the turn when nothing else needs doing, or to read a job with JobOutput. Short sleeps, background jobs and
  services that sleep in a loop are unaffected; the prompt says the same next to SubAgent.

## 2026-09-13

- **Every overlay is rendered in the document, not where it was declared.** The Access sheet of a service
  (like its menu before it) sat inside a pressable card: while the mouse button was down the card's press
  transform made it the containing block of the fixed sheet, the sheet snapped onto the card with its body
  clipped, and the release landed outside "Local only". Sheets, the file preview, the confirmation dialog and
  the command-result and model-picker panels now go through one portal that also keeps their clicks from
  reaching the row underneath; a browser check drives the real mouse over the Access sheet.
- **A compaction is visible while it runs.** The session shows "Compacting" with a progress bar in the chat
  (how many messages, which part of the transcript is being summarised, merging, writing) and in the agents
  list, whether it was started from the Mini App or with `/compact` in Telegram; the stream carries the
  progress, so nothing has to be guessed at.
- **The session layout is remembered.** The pane opened on the right (files, MCP servers) and whether the
  session panel is shown stay as set across sessions and reloads.
- **Agents list: a shared directory groups its owner too.** The session a directory was made for sits in the
  group with the agents that joined it, and the group is named after that session.
- **Every agent has its own board.** `BoardList`, `BoardGet` and `BoardUpdate` see the tasks created by the
  session and its subagents, plus the tasks the operator posted to nobody in particular; another agent's tasks
  are not on it, so a loop agent reading "the board" reads its own plan and cannot pick up a colleague's bug
  fix. The work-in-progress limit counts what one agent holds, not the whole installation. The operator's board
  in the Mini App still shows everything, says whose board each task is on, and a new task can be addressed to
  one agent (`session_id` on `POST /api/board`) or left for whoever takes it.
- **A provider outage no longer ends the task.** The core retries a failed stream in place for seconds; when
  the provider stays unreachable the run failed and stayed failed until the operator wrote something. The host
  now drives the turn again after a wait that doubles per consecutive failure (`ops.provider_retry_*`, 30 s to
  10 min, six attempts), unless the session moved on meanwhile.

## 2026-09-11

- **The app is an application.** Every screen is an address under `/app` (`/app/agents/<id>` is a session,
  `/app/settings/models` a settings section), so Back, a reload, Telegram's back button and a link all land on
  the same screen; the server answers the app for any of its paths. A phone shows four tabs (Agents, Inbox,
  Board, More) with the rest behind More; a desktop has a rail with grouped destinations that folds to icons, a
  search-and-go palette on Ctrl/⌘ K, and `g` + a letter to jump between screens. Each screen names itself and
  keeps its actions in its header; the brand line is gone.
- **Rows instead of cards.** Agents are grouped by what they need (Needs you, Working, Loops, Idle) and carry the
  model, the time and the loop line, with subagents inside the leader's card and no raw ids. Inbox entries have a
  kind icon and severity, repeats fold into one card with a count, and a pending change is a card with Approve
  and Reject on it. The board is a kanban on a wide screen (cards drag between columns) and sections on a phone;
  a task shows its priority as a stripe and its checklist as a bar. A schedule reads as a sentence in the reader's
  own clock and is made from a moment, a daily or weekly time or a cadence; cron stays for the rest. Services
  open with one button and say who can reach them in plain words. Memories are clamped cards with bulk selection
  from the header. Usage leads with what is metered today, the tightest quota and the tokens, and every quota
  line says what is left and when it resets. Settings is an index of sections, side by side on a wide screen.
- **A session in less chrome.** The header is back, title and one status line (model, context when it matters,
  subagents, loop) with an overflow menu; tokens, cost, ids and the settings live in the Session info sheet. A
  live bar over the composer says which step the agent is on; the composer is one line, Stop asks first, and
  revert and fork sit in a menu on the message. On wide screens the sessions list can stay beside the
  conversation and the inspector sits on the right.
- **Shared behaviour.** Confirmations say what the action does and focus the safe button; deletions can be
  undone for five seconds; Escape closes only the top layer; times, tokens, money and schedules format through
  one module in the reader's locale, never with seconds or an ISO timestamp; `idle` is grey, so working and
  waiting stand out. A schedule can be edited and paused (`PATCH /api/schedules/{id}`), and the roster carries
  each session's model.
- **Removed models stay removed.** The Claude subscription seed re-added its presets on every start; a seed is
  now applied once and recorded in the config (`seeded`).
- **Settings, models and clients.** One line per model and per client — label, client · model, and pills for
  default, fallback, thinking, images and window — that opens into an editing panel; the same rows stack on a
  phone and spread on a desktop.
- **Rebuild without the outage.** The supervisor preflights a merged revision on a candidate checkout while
  the bot keeps serving, and stops it only to sync dependencies and restart; a revision that fails the
  preflight never touches the running bot. Sandbox wrappers the bot leaves behind are reaped.
- **Services run inside the sandbox.** `ServiceStart` ran its command outside the wall `Exec` has, and the agent
  used it to write where `Exec` could not. A service now runs under the same sandbox; the worktrees a session
  opens with `SelfWorkspace` are writable for that session's commands, which is where those writes belonged.
  A service can be removed from the app (stopped first if it runs); subagents are no longer listed twice in a
  session's sidebar.
- **Fallback chain.** A rung whose context window cannot hold the current prompt plus its output cap is
  skipped with that reason; when nothing fits, the loop retries where it was instead of ending the run on a
  model that could not take it. A subagent that ends without a reply names the error that ended it.
- **Compaction.** The whole-history pass also runs before a run that would start over the ratio (a session
  switched to a smaller-window model); the summariser's cap fits a summary in any script, a unit the
  summariser keeps failing on is left alone, and a compaction pass no longer renames the topic there and back.
- **OpenCode Go.** A provider kind `opencode` for the OpenCode Go / Zen gateway: the key proxy knows the upstream
  (`OPENCODE_API_KEY`), every request carries the session id the gateway routes and caches by, thinking goes out
  in DeepSeek's shape, and presets for its models carry the gateway's list prices so the metered spend tracks the
  subscription's allowance. Prices for the gateway's models are refreshed daily from models.dev (the operator's own
  entries win), and the Usage screen shows the subscription's 5-hour, weekly and monthly allowance windows next
  to the Codex, Grok and Claude ones.

## 2026-09-10

- **Reasoning that outruns the output cap.** The core no longer keeps a reasoning block the cap cut, and no
  longer asks the model to resume it: the retry sends the same prompt with the effort lowered, then with thinking
  off, at most twice, and the knobs return afterwards. DeepSeek presets send the effort names DeepSeek knows
  (`medium` is its default `high`). Size a DeepSeek preset's `max_output_tokens` at the vendor's thinking-mode
  default, 64K: at 32K the model ran out of budget while still reasoning on hard tasks.
- **Bench.** Memory tools are off in benchmark sessions; an Exec that hits its timeout says how to run the
  command in the background; a task that declares GPUs is excluded with `-x` rather than aborting the job.
- **Self-development gates.** `SelfPropose` takes an `execution_path`; a host-module change is refused when nothing
  reaches it, when no passing Verify receipt names the changed code, or when a large change does not say what it
  replaces. The preflight asserts every module is reachable from the entry points.
- **Tool policy.** Built-in rules refuse commands that act on the machine, the operator's paths or checkouts; a
  forced push, deleting a workspace or a host outside the egress allowlist need the operator's approval key
  (`/allow <key>`, the app, or the API). Operator rules (`[policy]`) tighten, never loosen. Operator scripts
  (`[hooks]`) run before and after tools and after runs.
- **Bench.** `daedalus bench <manifest>` runs recorded tasks headless and records verdict, turns, tokens, cost and a
  trajectory per task; `daedalus.bench.harbor:DaedalusAgent` runs the same loop under Harbor against benchmark
  containers. A provider endpoint can pin its sampling temperature.
- **Tools.** `Exec(background=true)` with `JobOutput`/`JobKill`/`JobList`; long output keeps head and tail and is
  spilled to a file; `Edit` matches loosely and shows the closest lines on a miss; `MultiEdit`; a written Python
  file is parsed and linted in the result; `SubAgent` takes `expects`, `deliverable` and `persona`; `Skill` fills
  a recipe's parameters; `SkillDraft` saves a skill distilled from a session.
- **Modes and budgets.** A `plan` mode allows only read-only tools until the operator switches it; runs can be
  capped by active minutes and by tokens; the compaction summariser and memory extraction can run on a cheaper
  preset; `AGENTS.md` and the session's open board tasks ride along in the prompt; the board writes `PLAN.md`.
- **Ops.** The sandbox fails closed; every tool call leaves a timing row and every network host an egress row
  (shown in the app); a session exports as one Markdown file; `deploy/setup.sh` sets a new installation up.
- **Memory.** Recall ranks with BM25 and recency; optional extraction of durable facts after a run.
