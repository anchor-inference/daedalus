# The HTTP API, where the app is not enough

Everything the app does it does over the same API, with the same token (`X-Daedalus-Token`, or the
browser session cookie), so anything the app can show you a script can fetch. Some of those
endpoints are worth naming here.

**Finding a file.** `GET /api/sessions/{id}/files/search?q=&limit=` searches the session's tree by
name: a case-insensitive substring, or a glob when `q` carries one of `*?[` — `*.py` matches the
name, `src/**/*.py` the path. It answers `{"query", "results": [{"path", "kind", "size", "mtime"}],
"truncated", "engine"}`, where `kind` is `file` or `dir` and `engine` says whether ripgrep or the
built-in walk produced the list. `GET …/files/grep?q=&limit=` is the same search over file
*contents* — `q` is matched literally, never as a pattern — and answers
`{"query", "hits": [{"path", "line", "text"}], "truncated"}`. Both are bounded rather than complete:
at most 200 results, 20,000 paths looked at, and a fifth of a second of wall clock for names or one
second for contents, whichever runs out first, with `truncated` saying so. Both reach the filesystem
through the containment the file browser uses, so a symlink out of the tree, a `..` and anything
belonging to the installation itself are absent from the answer rather than refused. Content search
needs ripgrep: without it, `files/grep` answers **501** and a sentence saying to search by name.

**A chat's changes.** `GET /api/sessions/{id}/changes` lists what changed in the folder the chat works
in against its last commit: `{"repository", "env", "directory", "root", "prefix", "branch", "head",
"upstream", "ahead", "behind", "files": [{"path", "status", "added", "removed", "binary"}], "added",
"removed", "truncated", "busy"}`. `status` is git's letter or `?` for a file git does not track yet;
paths are from the repository's top, and a chat in a sub-folder sees only that sub-folder. A folder
outside any repository is `"repository": false`, not an error, and so is a remote conversation's,
whose tools run on your own machine where this host cannot run git (`"reason": "out_of_reach"`). At
most 500 files are listed, with `truncated` saying there are more. `GET …/changes/diff?path=` is one
file's unified diff, cut at 512 KB, with `binary` for a file git only says differs. `POST
…/changes/revert` with `{"confirm": true, "paths": [...]}` or `{"confirm": true, "all": true}` puts the
files back as committed and **deletes** new ones, answering `restored` and `deleted`; `POST
/api/sessions/{id}/commit` with `{"message", "paths"?}` commits those files, or every changed one, as
the identity the repository's git configuration names, and answers `commit`. Neither pushes. Both
take only paths the list shows, exactly, are refused with **409** while a run of the chat — or of
another chat in the same folder — is in progress or waits on a question, and publish a
`session.changes` event. git runs where the chat's tools run, through that environment's terminal
daemon, with the repository's hooks, external diffs, pager, signing program and prompts switched off.
Whether to offer the tab at all needs no git: the session detail (`GET /api/sessions/{id}`) carries
`repository` beside `branch`, read from the folder's `.git` and `HEAD` files on every poll — `true` in a
repository (a detached `HEAD` included, with `branch` null), `false` outside one, `null` while it is not
known. For a chat working in a host folder both come from git on the host through the terminal daemon,
kept for fifteen seconds and asked again in the background, so they are `null` until the host first
answers; a remote conversation's are always `null`.

**The queue in front of a working agent.** A message sent to a session that is already running is a
steer: it waits in a queue and is placed in front of the model's next call rather than starting a
second run. `GET /api/sessions/{id}/steer` lists what is still waiting, oldest first, as
`[{"id", "text", "queued_at"}]`, and `DELETE /api/sessions/{id}/steer/{id}` takes one back — **409**
once the run has read it, because by then it is in the history and no longer in a queue. The ids are
the ones the queue is stored under, so they survive a restart and mean the same thing to every
client. `POST /api/sessions/{id}/steer/{id}` hands a waiting follow-up to the run at its next step;
with `?interrupt=true` it also breaks off the tool calls under way (a command is ended, a wait gives
up, as Stop would), each answering that the operator interrupted it, so the message is read at once
rather than after a long call. It answers `{"steered": true, "interrupted": <calls broken off>}`, and
**409** when the message has already reached the agent or the run is over. Whenever the queue changes — a steer taken in, one withdrawn, or a round placing what was
waiting — the session's event stream (`GET /api/sessions/{id}/stream`) carries a `steer_changed`
event with the whole queue in its payload, so a composer draws its cards from the events and never
polls.

**What ran on your terminal.** A remote conversation's tools run on the operator's own machine through
`daedalus-cli`, and every request the server sent there, or held while the
terminal was away, is kept for 90 days: `GET /api/remote/calls?session=<id>&device=<id>&limit=` answers
`{"calls": [{"id", "session_id", "tool_call_id", "seq", "device_id", "tool", "method", "intent", "title",
"state", "delivery", "outcome", "created_at", "updated_at"}]}`, newest first. `state` is `held`, `sent`,
`done`, `failed`, `refused` (the terminal's guard or folder said no), `lost` (sent, and the terminal came
back without knowing it, so it was not run again) or `cancelled`; `delivery` is `not_delivered`,
`delivered` or `unknown`. A terminal's own credential does not open it. While such a command runs, the
session's event stream carries its output as `remote_output` events (`{tool_call_id, delta}`), live only
and never replayed: the tool's result is the copy that counts.

**Notes beside a conversation.** Every chat has notes, and so does its project when it is a real one
(a plain chat's scratch project has none). `GET /api/sessions/{id}/notes` answers both at once:
`{"session_id", "project": {"id", "name"} | null, "chat": {"notes", "files"}, "project_scope": {"notes",
"files"} | null}`, where a note is `{"id", "scope", "scope_id", "title", "body", "color", "pinned",
"position", "version", "created_at", "updated_at", "updated_by"}` and its body is Markdown. `POST` to the
same address with `{"scope", "title", "body"}` makes one; `PATCH /api/notes/{id}` changes its words with
the `version` they were typed on and answers **409** with `{"detail": {"note": …}}` — the note as it now
is — when someone saved in between (`force: true` keeps the sent words anyway). Pinning and a colour
never move the version. `DELETE` keeps the note for a day so `POST …/restore` can bring it back. Files
go up as multipart to `POST /api/sessions/{id}/notes/files` (`scope`, repeated `files`, 50 MB each) and
come back from `GET /api/notes/files/{id}/download`. A note shows a file with plain relative Markdown,
`![name](files/<file id>/<name>)` for a picture and `[name](files/<file id>/<name>)` for anything else:
the id is what counts and the name is only there to be read, so renaming breaks nothing, a chat's note
can show its project's files the same way, and a note exported as a zip keeps its files at exactly
those paths, so the links work in any Markdown reader. `DELETE /api/notes/files/{id}` answers **409**
with the notes that still show the file until `?force=true`. Each change is announced live as
`notes.changed` on the event stream below. The agent reads and writes the same notes through its
on-demand `notes` tool group (`NotesList`, `NoteRead`, `NoteWrite`, `NoteDelete`, `NoteAttach`); notes
are never put into its prompt.

**Artifacts.** An artifact is a typed, versioned set of files that belongs to a chat or a project:
a `page` (`index.html` and the files beside it) or a `design` (one canvas: a `canvas.json` of version 2
holding the artboards' boxes, one HTML file per artboard, and the elements the app draws itself — text,
stickies, shapes, sections, arrows, pen paths, pictures from the assets and embeds of other artifacts). `GET /api/artifacts?session_id=` lists the chat's artifacts and its project's,
`?project_id=` one project's, and no query all of them, as `{"artifacts": [...]}` newest first, each
`{"id", "type", "title", "session_id", "project_id", "version", "created_at", "updated_at", "link", "shared"}`.
`POST /api/artifacts` with `{"type", "title", "session_id" | "project_id"}` makes one at version 0 (no
files); `GET /api/artifacts/{id}?version=` answers `{"artifact", "version"}`, a version being `{"n",
"author", "label", "created_at", "files": [{"path", "sha256", "size", "content_type"}]}`. `PATCH` renames,
`DELETE` puts it in the trash for a day, `GET …/versions` lists the versions without their files and `GET
…/file/{path}?version=` answers one file's bytes. Every write is a new version: `POST …/publish` with
`{"base_version", "files": {path: text | null}, "encoding"?: "utf8" | "base64", "label"?}` puts and
removes files, `POST …/edit` with `{"base_version", "path", "edits": [{"old", "new"}]}` replaces text in
one file, `POST …/restore` with `{"version"}` brings an earlier one back. A write is refused only when a
file it touches changed after its base version: **409** with `{"error": "conflict", "live_version",
"files"}`; otherwise it lands on top of the live version, and a write that changes nothing makes no
version. An edit whose old text is not found exactly once is **422** with `{"error": "edit", "index",
"reason": "not_found" | "ambiguous"}`. `POST …/assets` (multipart `file`) keeps a picture or a font
beside the artifact, served as `_blob/<id>`; `GET …/assets` lists them and `GET …/assets/{asset}` answers
one from the app's own origin, inert. `GET /api/canvas-links/{canvas id}` answers `{"id", "link"}`, the
design an old canvas became, for the `/app/canvas/<id>` links in older chat messages. `POST …/share` with
`{"version"?: n | null}` makes the artifact's public link (or changes which version it shows, keeping its
address) and answers `{"token", "url_path": "/share/<token>/", "version", "created_at"}`; `GET …/share`
answers the link in force or `null`; `DELETE …/share` revokes it (`{"revoked"}`), after which sharing again
gives a new token. Anyone holding a link reads, without a credential, `/share/<token>/` (the viewer shell,
**503** when the app's `share.html` is not built), `/share/<token>/meta` (`{"title", "type", "version",
"files", "assets", "canvas", "base"}`) and `/share/<token>/a/<path>` (the files at the shared version, the
assets under `_blob/`, the runtime as `support.js`, each under the door's sandboxed policy); every answer
there is `noindex`, and a revoked or unknown token is **404**.
`GET …/frame?version=` answers `{"base", "expires_at"}`, a signed address on the services door under
`/a/<token>/`, where the artifact is served in a sandbox of its own (**409** `{"error": "needs_door"}`
when there is no services address). `POST …/export` with
`{"format": "png" | "pdf" | "svg" | "html" | "zip", "version"?, "paths"?, "scale"?: 1–2, "paper"?: "a4" |
"letter", "whole_canvas"?, "page"?, "select"?, "theme"?: "dark" | "light", "element"?}` answers the file itself as an attachment (`Content-Disposition` with an
ASCII `filename` and a UTF-8 `filename*`), the version it shows in `X-Artifact-Version` and what it could not
carry along as a JSON list in `X-Export-Notes`. PNG, PDF and SVG are rendered in a headless Chromium through
the same door; several artboards come as a zip of one file each (PDF merges them in order), and
`whole_canvas` draws a design's page as the app shows it, artboards and elements, in the `theme` asked for;
`select` names artboards and canvas elements and draws only those, cut to their box; `element` cuts a PNG or
an SVG of the one file in `paths` to one element of it, named by its child indices from `<body>` (`0/2/1`).
Where no headless Chromium is installed
those three answer **503** `{"error": "no_browser", "detail"}`; html and zip need none. A request the artifact cannot answer is **400** `{"error": "export"}`, a render that
failed **502** `{"error": "render"}`.
Each change is announced live
as `artifact.changed` with `{"id", "version", "author", "paths", "change", "shared"}`. The agent works on the same artifacts
through its on-demand `artifacts` tool group (`ArtifactCreate`, `ArtifactList`, `ArtifactRead`,
`ArtifactWrite`, `ArtifactEdit`, `CanvasEdit`, `ArtifactUpload`, `ArtifactCheck`, `ArtifactExport`,
`ArtifactShare`, `ArtifactComments`, `ArtifactCommentReply`).

**Artifact comments.** A thread is pinned to an artifact by an `anchor` `{"file"?, "address"?, "words"?,
"x"?, "y"?, "version"?}`: `address` is an artboard element's `<file>#<tid>:<path>` or a canvas
element's `canvas.json#<id>`, `x` and `y` are fractions of that element's box (canvas coordinates when there is no address), `version` the one the operator saw
(default the live one), and the anchor is kept as given, so a later version may no longer have that
element. `GET /api/artifacts/{id}/comments?status=open|resolved|all` answers `{"threads": [{"id",
"artifact_id", "anchor", "status", "created_at", "updated_at", "messages": [{"id", "author", "text",
"created_at", "sent_to_agent", "session_id"}]}]}`. `POST …/comments` with `{"anchor", "text",
"send_to_agent"?, "session_id"?}` opens a thread, `POST …/comments/{thread}/messages` with `{"text",
"send_to_agent"?, "session_id"?}` replies (an operator's reply opens a resolved thread again), `PATCH
…/comments/{thread}` with `{"status": "open" | "resolved"}` resolves or reopens, `DELETE` deletes. Those
three writes answer `{"thread", "delivery"}`. A message goes on to the agent when `send_to_agent` is true
or its text names `@agent` or `@агент`: into the chat named by `session_id`, else the chat the thread
went to before, else the artifact's chat, else the project's chat whose agent wrote its latest version,
as the operator's message (a run starts, or it waits for the turn under way). `delivery` is then
`{"sent": true, "session_id", "run_id"}` or `{"sent": false, "error": "no_chat" | "refused", "detail"}`,
the comment kept either way; `POST …/comments/{thread}/send` with `{"message_id"?, "session_id"?}` sends
it later. Changes are announced as `artifact.comments` with `{"id", "thread_id", "change", "author"}`.

**What is open in an artifact.** `POST /api/sessions/{id}/messages` (and `/upload`, as a JSON form field)
takes `artifact_context`: `{"artifact_id", "version", "mode": "canvas" | "focused" | "present" | "page",
"page"?, "visible": [file ≤20], "selected": [address ≤20], "selection": [{"id", "kind", "label"} ≤5],
"words"?, "dirty", "edits", "errored": [file ≤10], "first_error"?}`, the app's view of an open artifact
as the message was written. It reaches the model before the words as an `<artifact-view-context>` block
and is never shown as the operator's text. A context out of shape, too long, for an artifact the chat
cannot see or for a version it never had is dropped whole; the message goes regardless.

**Everything that happens, as one stream.** `GET /api/events` is a server-sent event stream of what
happens to sessions, terminals, staff and notifications. It opens with a `hello` frame carrying
`head` (the newest event number) and `oldest` (the oldest one still kept), then sends each event
with its number as the `id:` line and `{"seq", "at", "type", "project_id", "session_id",
"staff_id", "terminal_id", "payload"}` as its data, and a `: keepalive` comment every 15 seconds.
`types=` narrows it to a comma-separated list of names or prefixes ending in a dot
(`types=run.,terminal.bell`). `after=<seq>` — or `Last-Event-ID` on a reconnect — replays what was
missed and goes on live without a gap; a cursor older than what is kept (seven days by default),
ahead of the stream, or more than 5,000 events behind gets one `resync` frame instead, and the
client re-reads what it shows. The events are stored before they are sent, so a script that
remembers the last number it handled never misses one across a restart of the agent.

**What the operator is looking at.** Each window of the app reports itself with `POST
/api/presence` — `{"client", "kind", "visible", "focused", "sessions", "terminals", "projects",
"lang", "tz"}`, at most four sessions — every 20 seconds while it is visible and whenever that
changes (**204**). A window that is visible, focused and shows a session is *attending* it: a run that
ends there is marked as watched, and a result nobody attended, from a session whose answers do not go
to Telegram, leaves `unread_result` on the session until someone opens it or writes to it. A report
counts for a minute; a window that also holds `/api/events?client=<its id>` stops counting five
seconds after that stream drops. `kind=launcher` on the stream marks a desktop launcher listening
for notifications, which is never a presence. A refused tool call can be answered either way from
any client: `POST /api/sessions/{id}/policy/grant` or `…/policy/refuse` with `{"key"}`, and the
stream carries `permission.pending` and `permission.resolved` for it. `GET …/policy/similar/{key}`
says what "Allow similar" would grant for an open request (the same tool and rule, with its command
prefix, folder or host, as `label`), or `null`; `POST …/policy/grant-similar` with `{"key"}` grants
that family until the session ends and answers every open request it covers. For a call to an MCP
tool the same answer carries `server`: `{"name", "hours", "default_hours"}`, and `POST
…/policy/grant-server` with `{"key", "hours"}` (or `{"server", "hours"}`; `hours` is 1, 2, 6 or 12, and 0
for the rest of the session) allows every tool of that server for that long. `GET …/policy/standing`
lists the session's standing grants of both kinds with the time each has left, and `DELETE
…/policy/standing/{id}` takes one back. A guest's turn, and a run that has read another agent's reply,
neither uses nor makes one. The same answer carries `project`: `{"available": true, "project": {"id",
"name"}}` when the family can also be allowed for every chat of the chat's project, or `{"available":
false, "reason"}`; `POST …/policy/grant-project` with `{"key"}` does it, with the same family and the same
matcher as the session grant, until it is taken back, and answers 400 with the reason for a chat in no
project, a call the auto-review blocked, a question that is always asked again (anything but a host outside
the egress allowlist, an MCP tool's annotations and the operator's own rules) and an orchestrator's
request. `GET /api/projects/{id}/approval-rules` lists a project's rules (`{"rules": [{"id", "tool",
"rule", "kind", "value", "hosts", "label", "created_at", "session_id", "via"}]}`) and `DELETE
…/approval-rules/{rule_id}` takes one back for every chat; `GET …/policy/standing` lists them too, as
`project`. Granting announces `permission.resolved` with `scope: "project"` and `rule_id`, and a change of the
list `project.changed` with `change: "approvals"`. `POST /api/providers/{id}/test` reads the endpoint's
model list through the adapter requests use and answers `{"ok", "latency_ms", "status", "detail",
"models"?}` within eight seconds; an endpoint that is down or refuses the key is the answer with `ok` false,
and only an id that names nothing is a 404. An action the
operator's rules hand back (`docs/POLICY.md`, *Action rules*) arrives as `permission.pending` with
`kind: "handoff"` and is closed with `POST /api/sessions/{id}/handoffs/{key}/done`; it cannot be
granted. A call the auto-review blocked arrives as `permission.pending` with `blocked: {"reason",
"category", "level"}` and `routed_to: "operator"`; `…/policy/grant` with its key is *Allow anyway*
(once, logged as the verdict `override`; a second grant of the same key and an orchestrator's are
refused with 400). `GET /api/action-rules` answers `{"categories", "levels", "defaults", "log"}` for Settings →
Working rules: the categories and levels the host knows, in order, and the auto-review's latest decisions
(`limit=`, newest first); the levels themselves are the `action_rules` section of `/api/settings`.

**Notifications.** Everything that wants your attention — a failed run, a scheduled task's result, a
loop that needs an answer, a service that did not come back — is one row of the notification centre
(the Inbox screen, and `/inbox` in Telegram). `GET /api/notifications?view=all|unseen|problems|needs_you`
lists them newest first, with `before=<id>` and `limit=` for paging, and answers
`{"entries", "next_before", "summary"}`; the summary is `{"unseen", "needs_you"}`, also at
`GET /api/notifications/summary` and in `/api/status`. `POST /api/notifications/seen` takes one of
`{"ids": [...]}`, `{"all": true}` or `{"session_id": "..."}`, and `DELETE /api/notifications/{id}`
removes one. Each new or repeated notification is also a `notify` event on `/api/events`, and each
change of what was seen a `notify.seen` event, so a client can keep its badge without polling. A
quiet notification is kept as a record and never counts as unseen.

Where a notification goes is decided once, on the host, from the `[notifications]` section of
`config.toml`: a matrix of categories against the channels (the app, push, the desktop launcher,
Telegram; each cell `on`, `off` or `urgent`), quiet hours in your time zone, muted projects, and what
you are looking at — nothing buzzes for the session on your screen, and nothing is pushed while a
window has your attention. What Telegram already delivered is not pushed again; a session kept off
Telegram stays off it; with no bot bound, Telegram plays no part. The reason for each channel is kept
in the entry's `delivered`. A question or a permission request can be answered from its notification:
`POST /api/notifications/{id}/act` with `{"action": "allow" | "deny" | "answer:<n>" | "open"}` (or
`{"action": "answer", "value": "..."}`); the first answer wins and a second one gets 409 with the
first one's outcome. `GET /api/notifications/preferences` returns the section with the configuration
revision, `PUT` saves it (`{"preferences", "base_revision"}`, 409 when stale), and
`POST /api/notifications/test` sends one notification through every channel there is and reports
each outcome.

An agent can notify you itself with the `Notify` tool (a title, a body, a level, a link, and a key that
updates the earlier notification with the same key instead of adding one). It goes through the same
routing, and each session may send `notify_tool_per_session` of them per `notify_tool_window_minutes`
(5 per 10 minutes) and `notify_tool_urgent_per_hour` urgent ones (2), because urgent passes through
quiet hours. Subagents and a project's staff do not have the tool: their work reaches you through the
agent or orchestrator that gave it to them.

**A project's board.** Every task whose project is set is on that project's board, and a task an
agent adds is drawn on the board of the project it works in. `GET /api/projects/{id}/board` answers
`{"project", "tasks", "needs_you", "counts", "staff"}`: each task carries its four-part `brief`
(`objective`, `deliverable`, `boundaries`, `done_when`) and its `assignee` with that staff member's
live status; `needs_you` is the project's open requests routed to the operator, read from the
requests themselves each time, so an answer from anywhere ends one. `POST` to the same address adds a
task with `{"title", "brief", "assignee_staff_id", "depends_on", "priority", "status"?}`; without
`status` its dependencies decide (`todo`, or `blocked` while one is open), and with it the task is made
in that column only where a move would take it: `todo` with nothing open before it, `blocked` always,
`doing` for a task you keep for yourself (`assignee_operator`) with nothing open; `review`, `done` and
`dropped` are refused (**409**, with the sentence the move gets). `PUT /api/board/{id}`
also takes `assignee_staff_id` (`""` unassigns), `brief` (the parts sent) and `depends_on`; `POST
/api/board/{id}/accept` moves a task from review to done, and on a task with a staff branch it is the
merge below (**409** when it is not in review, or the merge is refused); `GET /api/board?project=<id>`
is one project's tasks. A project's staff
and orchestrator see its whole board, move only their own tasks and never to done; an ordinary agent
keeps its own board, without the team's tasks. Each change is a `task.created`, `task.moved`,
`task.assigned` or `task.accepted` event naming its `actor`. `GET /api/board/{id}/events?limit=` is a
card's history, oldest first, from a table written with each change whichever path made it — a member's
report into review, a verdict, a dependent a close freed and a CI or contract change that sent it back
included, though those announce no event: one line per change of its status (`task.moved`), owner
(`task.assigned`), accepted result, title, priority or due date (`task.changed` with `field`), and its
removal, each with `actor` (`system` when no command made it), the command's `operation`, `cause` for a
dependent moved by another card, and `backfilled` for a line reconstructed from what was left when the
table was made, before which the card's history was not recorded.

**A card's contract and its acceptance.** A project task also carries `requirements`: the conditions
all of its work must meet, each numbered (`R1` …) with its `text`, `kind` (`quality`, `scope`,
`input` — a file the work starts from, `file_id` and `file_name` — or `constraint`), `source`
(`operator`, `orchestrator`, `answer:<request>`, `rule:<id>`), `state` (`active`, `superseded`,
`withdrawn`) and `deliveries`: which member was given it, in the brief or as a message, and when it
confirmed it (`acknowledged_at`) or opened the input (`opened_at`; a command-line member confirms in
words). Its `checklist` is its checks (`C1` …), one per line of the done-when, each with the member's
`evidence` (`how`, `result`) when it handed the work in and the orchestrator's `mark` (`ok`, `note`).
`acceptance_state` is how far the result is accepted, beside the column it is in: `handed_in` (its
member reported it done), `accepted` (the orchestrator marked every check and requirement),
`operator_approved` (you accepted or merged it) or `returned` (sent back for another round). The
orchestrator adds requirements with `Require`, and a member at work on the card is sent each one at
once; it accepts, returns or hands a result to you with `Accept` — a result it gives to you comes to
the review column with its marks — and says that nothing further follows one with `Decide`. A member's
done, stuck or needs-input, and a card left in todo with nobody on it, stay in the orchestrator's state
block until one of its decisions follows; a turn that ends with one still open is followed by one
`orchestrator.open_results` event, and never a second.
`GET /api/board/{id}/explorations` lists the explorations a card was raced by or is an attempt of
(`state`: `launching`, `running`, `ready`, `chosen`, `abandoned`; `winner_slot`, `budget_usd`,
`deadline_at`), each with its `attempts` (`slot`, `staff_name`, `harness`, `model`, `state`,
`task_id`, `forked`, `usd`, `unpriced`). Its orchestrator hears of one once, in an
`orchestrator.exploration` event, when every attempt has reported or its deadline or budget passed.

**What the operator sees of it.** `GET /api/projects/{id}/focus-state` is built from those rows and
never from a model: `counts` (`in_work`, `decisions`, `waiting_for_you`, `unconfirmed`,
`commitments`), `goals` (each open card with its owner, acceptance and next step or what it waits on),
`open_results` (the reports and cards waiting for the orchestrator's decision), `commitments` (what
it took on for you — one per ask of a message that asked several things — until kept) and `receipts`:
for each of your messages in its chat, by `seq`, the requirement it became and whether the member was
given and confirmed it, or the commitment it became and whether it was kept. A member's steps for you
(`Report(operator_steps=…)`: goal, steps, which account is which, what you see when it worked, and
whether the member walked them on the running version) reach you from the host word for word — a card
in the orchestrator's chat, a notification, and a file of the project. A message you send while a turn
is under way reaches the model with a note saying so; one that arrives as a turn ends opens the next
and is shown there (a message view's `delivery` says which). `POST /api/sessions/{id}/messages` takes
`reply_to: {"seq", "excerpt"}` for what the message answers, and `GET /api/sessions/{id}/search?q=`
finds messages inside one conversation by `seq`, which `#m<seq>` opens.

**Reviewing and merging a staff branch.** The orchestrator proposes, you merge. `GET
/api/board/{id}/review` reads, without changing anything, what merging the task's branch into its
folder's current branch would bring: `commits` (at most 50), `files` with their added and removed
lines, a bounded `patch`, the dry run's `conflicts` (`git merge-tree`), whether the folder is clean and
still on the branch the work was cut from, the staff member's verification `receipts`, and `blockers`,
each a `code` and a sentence, when Merge cannot be pressed. `POST /api/board/{id}/merge` merges it as a
merge commit, finishes the task and publishes `task.accepted`; the staff worktree is removed when its
member has nothing else to do in that folder, and the branch is deleted only once it is merged. A
conflict is never left in the folder: the merge is aborted, the task is marked `conflict` and
`task.merge_failed` wakes the orchestrator. `POST /api/board/{id}/reject` with `{"note"}` sends the work
back to its member. Nothing is pushed.

**A project's team at work.** `POST /api/staff/{id}/assign` with `{"task_id"}` gives a staff member a
task from its project's board; the task needs all four parts of its brief (objective, deliverable,
boundaries, done-when). It starts at once or waits in the project's launch queue, and the answer
says which: `{"state": "started" | "queued", "position", "reason", "detail"}`. A launch waits while
the project's concurrency is taken, while the member is busy with another task, while the task's
dependencies are open, for a few seconds between two launches of one project, and — for a
command-line member, which is a terminal session — while the machine already runs as many terminal
sessions as its cap allows or the terminals service is not there. Each member in
`GET /api/projects/{id}/staff` carries what it waits for under `queued`, and the listing the whole
queue under `queue`. `POST /api/staff/{id}/tell` (`{"text", "mode": "queue" | "steer" |
"interrupt"}`) answers with the message's receipt, and `GET /api/staff/{id}/messages` lists what was
sent, newest first, each with its delivery state; `…/interrupt`, `…/pause` (finish the turn, commit
what is uncommitted, start nothing new) and `…/release` (`{"keep_worktree"}`) control the live
session. What staff ask — a question, or a call the policy refused — is a request:
`GET /api/asks?project=<id>&routed_to=operator` lists the ones waiting for you, and
`POST /api/asks/{id}/answer` (`{"allow"}`, `{"selected": [...]}` or `{"text"}`, the id or its
six-character short form) answers one; the first answer wins, and a second gets 409 naming who was
first. A request the orchestrator leaves unanswered for ten minutes comes to you.

**A project's orchestrator.** `POST /api/projects/{id}/orchestrator` (`{"model", "autonomy",
"concurrency_cap"}`, each optional) switches it on: a chat of its own that runs the team and does none
of the work — its tools are the brief, the folders, the journal, the team, the board, a read-only
`Peek` into the files, `AskOperator` and `ProjectReport`, and nothing that writes a file or runs a
command. It runs the team with the same limits as your own routes: it hires (`Hire`, only on an
executor that can start here), changes and dismisses staff, hands out tasks (`Assign` refuses a brief
without all four parts), talks to them (`Tell`), reads what they did in bounded pages (`ReadStaff`),
and interrupts, pauses or releases them. It answers their requests within the project's autonomy:
under `ask` its answer to a question is only a suggestion to you and permissions are yours; under
`normal` it grants only by quoting a line of the brief's "allowed without the operator"; under `full`
it grants with a stated reason, and a command-line agent still starts in its usual permission mode.
It can always deny, or pass a request to you with its suggestion. `PATCH` the same address changes its model, autonomy or concurrency, `DELETE` switches it off
(its chat stays), and `POST …/orchestrator/replace` (`{"reason"}`) gives it a fresh chat that names
the one it replaces. It sleeps between turns and is woken by its project's events, gathered for twenty
seconds (at once for a question, a permission, an error or a stuck report); every turn begins with the
project as it is now, which `GET /api/projects/{id}/state` shows as it sees it. Its questions never
pause it: they are requests you answer like a staff member's, and the answer wakes it. Its model is
the project's own choice, else the default for project orchestrators in Settings → Models for tasks, else the
strongest preset; the model chip in its chat changes the project's choice. In `GET /api/sessions`
such a project carries `orchestrator: {"enabled", "session_id", "staff", "working", "needs_you"}`
(null for a project without one), and `GET /api/sessions/{id}` names what a session is to its
project: `orchestrator_of` (the project's id) or `staff` (`{"id", "session_id"}`).

**Your rules for a project.** A standing instruction — "whenever X, do Y", "never Z" — is a rule, not
a line of the brief: `POST /api/projects/{id}/journal` with `{"text", "kind": "rule"}` makes one (at
most 600 characters; at most ten rules and 1500 characters in force at once, so all of them are always
shown), and `POST /api/projects/{id}/journal/{entry}/lift` (`{"why"}`, optional) takes one out of
force. The orchestrator records what you tell it in its chat the same way, with `Journal(kind="rule")`.
Every rule in force is shown whole in the orchestrator's state block every turn and in the brief of
every task a member is handed, and the members at work on a task are told when a rule is made or
lifted. `GET …/journal` carries the rules in force as `rules` beside every page, and the entry of a
lifted rule has `lifted: true`.
It asks in batches — `AskOperator(questions=[{title, text, options, multi, …}])` — and takes back what
no longer matters with `WithdrawQuestions(ids, reason)`. A question still waiting is never asked again:
`AskOperator(op="update", id)` rewords it in place — the same id, so an answer you began to write stays;
its `detail` carries `revision` and `updated_at`, and an `ask.updated` event redraws it — and a new
question on the subject of an open one is refused with that one's id. What waits for you is a list in the Questions
tab of the panel beside its chat (a sheet behind the header's button on a phone), staff waiting on a
permission or an escalated question above its own questions; the chat itself shows one line, "N
questions waiting". Answer some, leave others — half-answered cards are drafts kept on the device — and
Send carries them together: `GET /api/questions?project=<id>` is the list, `POST
/api/projects/{id}/asks/answer` takes `[{"ask_id", "selected"?, "text"?, "note"?, "allow"?,
"always"?}]` and answers each item on its own (a request answered elsewhere first comes back as a
`conflict`), and the answers that won wake the orchestrator once, together. The main chat's tab is the
same list for every orchestrated project, grouped by project (`GET /api/questions`, `POST
/api/asks/answer`). An answer to a question may bring files: send the batch as multipart/form-data with
the list as `items` and the files as `files` parts, each item naming its own by their places
(`"files": [0, 1]`). They reach the orchestrator the way an upload into its chat does, kept by handle.

Every working session has the same list for its **side questions**: what its agent would like to ask
but need not wait for (`SideQuestion`; AskUser is for what it cannot continue without). The agent
takes one back the moment it settles it itself (`DropSideQuestion`), and a few at most wait at once.
`GET /api/questions?session=<id>` is the list, `POST /api/sessions/{id}/asks/answer` answers them in
a batch (JSON, or multipart with files as above) and hands the answers to the session as one message —
a steer while it works, a new turn when it is idle — with the files in its inbox; `POST
/api/sessions/{id}/asks/{ask_id}/dismiss` puts one aside without waking it. An `ask.side` event
(`change`: opened, answered, withdrawn — with the agent's `reason` — or dismissed) redraws the list.

An ordinary chat may have a **goal** (`/goal <objective>` through `POST /api/sessions/{id}/command`, or
`POST /api/sessions/{id}/goal` with `{"objective"}`; `GET` the same, and the session's own view carries it
as `goal`, null when there is none). Setting one sends the objective as your message, marked
`goal: {"kind": "set"}`. When a run answers, the judge (one small call, `[goal] preset`) reads the goal
against the end of the conversation and decides: not reached, with the next step, which arrives as a user
turn of origin `goal` marked `{"kind": "continue", "turn": n}`; reached or out of reach, which ends the
goal (`status` `done` or `impossible`, `note` the judge's words), writes a system row with `goal_event` into
the transcript and posts a notification; or a question, which waits in the session's side questions with
`asker: "goal"` and whose answer goes in as your message. The goal view has `status` (`active`, `paused`,
`done`, `impossible`, `capped`), `note`, the `turns` taken against `max_turns`, `max_minutes`, `usd_cap` and
`spent_usd` since it was set or resumed, and `waiting` / `working` while it is active. It stops at
`[goal] max_turns`, `max_minutes`, `usd_per_goal` (paid models only) or after `stall_turns` turns of its own
that called no tool, as `capped` with the cap in `note`. `POST …/goal/pause`, `POST …/goal/resume` (its caps
afresh, and a turn when nothing else waits) and `DELETE …/goal` act on it, each answering `{"goal"}`; a
`session.goal` event says it changed. Nothing is judged while a question, an approval or a queued message
waits, or after a run in which another agent's reply was read; a stopped or failed run pauses it. While a
subagent of the session still works, the end of the turn is not judged: the helper's report wakes the session
and that run's end is. Background jobs still running do not hold it back; the next step names them, and the
agent waits on the one it needs with JobWait.
`GET /api/goals` is the judge's spend today against `goal.usd_per_day`, the day's verdicts and how many
goals are active.
`GET /api/user-style` is the profile of how you write that the next-message guess learns from your own
messages and that the guess, the prompt coach and the goal's judge read; `DELETE` forgets it.
It sets its own alarms with `WakeMe` (in some minutes, at a moment, or on a cron at most every ten
minutes) and is woken with the note, even mid-turn; you can leave it one too. `GET|POST
/api/projects/{id}/wakeups` (`{"note", "in_minutes" | "at" | "cron"}`) and `DELETE …/wakeups/{id}` are
the Wake-ups panel of the project. A wake-up belongs to the project: a replaced orchestrator, or one
switched off and on again, gets the ones set before.

A watch is "when this happens, do that", set by the orchestrator (`Watch`) or by you from the same
panel. It waits for a member to finish a turn, ask, need a permission, crash or go silent; a task to
move; a terminal to print a pattern (matched by the terminal daemon, so it never polls); a new commit
on a branch; or a webhook — a pull request, a CI result, or any payload matching a pattern. Then it
wakes the orchestrator, tells a member something, or notifies you. Every watch has a cooldown (at
least a minute), may be set to fire once, and switches itself off, with a journal entry, after twelve
fires in an hour; nothing the orchestrator does itself fires one. `GET|POST
/api/projects/{id}/watches` (`{"when", "then", "cooldown_minutes", "once", "note"}`), `PATCH …/{id}`
(`{"enabled", "note", "cooldown_minutes"}`) and `DELETE …/{id}`. Every accepted webhook is published
as `webhook.received`; a provider with `deliver = "events"` in its `[webhooks.<name>]` section starts no
run of its own and is there only for the watches.

**A project in Telegram.** With a bot bound, a project whose orchestrator is on gets a forum topic under
the project's name. You write there and the orchestrator receives it; its own turns do not stream into
the topic and its replies stay in the app. The topic shows only the orchestrator's reports and
notifications and every request of the project that waits on you — its questions, the folders it asks
for, the staff requests it escalated — with buttons that answer them (the first answer wins, wherever it
was given; a late tap is told who was first) and a reply that answers in words. A request to act on the
host is answered in the app only. Staff, subagents and the notification router never post there.
Replacing the orchestrator keeps the topic, switching it off closes it, renaming the project renames it.
Without a forum (private mode) the same posts come to the private chat under `[project name]`, and a
reply to one goes to that project's orchestrator rather than to the chat's current session. Without a
bot, nothing of this exists and the app has it all.

**What a project spends.** `GET /api/projects/{id}/usage` answers `{"staff", "orchestrator", "other",
"total"}`, each with `today` (the operator's day), `week` (the last 7 days) and `all`, as `{"usd",
"tokens", "unpriced"}`. A Daedalus member is charged for its sessions and their subagents, counted once;
a command-line member for the latest usage its CLI reported, with `subscription` holding the share of the
subscription window used. Calls nobody priced are counted in `unpriced`, never as zero dollars. The team
rows, the project's column and the top of its journal show it, and the orchestrator's state block reads
the same numbers.

**Files between the operator, the orchestrators and staff.** A path means something in one place
only — an orchestrator's inbox in the agent's container does not exist on the host where a
command-line member works — so files travel by *handle*, `att:<id>`. A file you attach in the main chat
or a project orchestrator's chat is kept by the host (the bytes in the blob store) and the model is
told its handle; the main orchestrator reads its files with `Files` and passes them on with
`Delegate(files=…)` or `CreateProject(files=…)`, and the project gets the same handle. A project
orchestrator reads one with `Peek(path="att:…")` (`Peek(op="files")` lists them) and hands it to a
member with `Assign(files=…)` or `Tell(files=…)`, which also take paths in the project's folders. The
host copies each file into the member's own folder, `.agents/inbox/<task>/` (a `.gitignore` of `*`
there keeps it out of git), before the brief that names that path: directly for a member of the
agent's own environment, through the host terminal's `fs.write` for a member on the host — which
writes nowhere but such an inbox. A member names its results in `Report(artifacts=…)`; files among
them are copied back and become the project's handles, which the orchestrator can pass on and put in
`ProjectReport(files=…)` for you and the main orchestrator. Every handle in a chat is a file card you
can download or preview (`GET /api/files?ids=…`, `GET /api/files/{id}/download`); `GET /api/files/{id}`
lists where a file may be used and every time it moved, with who, where, its size and its hash. One
file is at most 50 MB, one hand-over at most 20 files.

**The main orchestrator.** One chat, the home of the app's orchestration mode (the sidebar's
mode menu; on a phone, the first row of that mode's list), where you say "in Bakery, add a
gluten-free menu": it hands the work to that project's orchestrator as a *dispatch* and follows it. It
never touches files, staff or a board; its tools are `Projects`, `Delegate`, `Progress`, `Cancel`,
`CreateProject`, `Answer` and `Files`, beside `Notify`, `StaySilent` and the history tools. A dispatch wakes the
project's orchestrator at once and is closed by exactly one `ProjectReport` with its id (done or
blocked); a progress report is a message on it. The main orchestrator is woken only by those reports
and by a dispatch that went quiet for `dispatcher.stalled_minutes` (30) while nobody in its project
worked, and it tells you in a line or two — pushed to your phone when you are not looking at its chat.
A question a project puts to you about a dispatch (`AskOperator(dispatch_id=…)`) is shown in the main
chat as well as the project's, as one request answered once wherever you answer it; its model is not
woken for it. It answers one for you only when your latest message says the answer (`Answer` quotes
your words), and never a permission. Its model is Settings → Models for tasks → Main orchestrator, a mid-tier
preset unless you choose one; the model chip in its chat writes that setting. `GET /api/main` is the
chat as the app draws it (the session, the dispatches, the questions), `POST /api/main` opens it the
first time and `POST /api/main/replace` gives it a fresh chat; `GET /api/dispatches/{id}` and `POST
/api/dispatches/{id}/cancel` (`{"reason"}`) are a dispatch's card. With a Telegram bot it lives in the
General topic of a forum — plain text there is for it, and a reply to another session's post in
General still goes to that session — or, without a forum, it speaks in the private chat under "🧭 Main";
a reply to one of its posts reaches it and `/main` makes it the chat's session. Its questions are
posted there once, with buttons, and never in the project's topic.

`CreateProject` makes a project only after you confirm it on a card in the main chat — a misheard
name never becomes a folder. A container folder must lie under `dispatcher.container_roots` (by default
the folders your container projects already live in); a host folder is looked at on your machine
through the host terminal, and a card for one is answered in the app alone. On "Create" the folders
are made if asked, the project's orchestrator is switched on and handed dispatch #1: survey the folders
and write the brief. Until that dispatch is done — or you press "Finish setup" (`POST
/api/projects/{id}/setup/finish`) — every question the project asks is shown in the main chat too.

A command-line member runs its CLI in a terminal of its own, which you can open like any other. The
launch answers the CLI's folder-trust question on screen before the task is given, and a CLI that
cannot get ready — signed out, or stuck on a screen it does not recognise within `ready_timeout_s` —
shows as an error with that screen, its terminal left open for you. A working CLI that goes quiet has
its screen read: an idle prompt seen twice ends the turn, anything less shows as silence, never as
a failure. Its team tools post to the terminal service's hook listener and are answered there. The
CLIs keep running when the host restarts, and the host takes them up again where they were. A member
is busy only while its session works a task that is still being worked: once the task is done, in
review or dropped, its next task goes into the same session as its next message, when the session
stands in the task's folder, and starts a new session otherwise. A row left grey over an idle prompt,
or working on a task that is over, is settled at start and by the team's ticker.

Claude Code is the first CLI that works as staff. Each launch gets its own settings overlay (hooks
through the terminal service, the team tools allowed), a short statement of how to talk to the team
in its system prompt, and a `daedalus-team` skill, all in the launch's directory and never in your
own configuration or the project. Its permission requests and questions go to the orchestrator or to
you as requests, answered through the held hook while Claude's own dialog stays on screen for you to
answer there too. Messages go one at a time, only when the CLI can take them and never into a dialog,
and each shows how far it got (`GET /api/staff/{id}/messages`); a turn that ends without a report is
passed on with its last words. `GET /api/staff/{id}/session`, `…/transcript`, `…/events` and
`…/changes` are what the staff view reads, and `POST /api/staff/{id}/messages` and `…/seen` its
composer and its "read". The self-check after an update runs one short session, with one tiny prompt
on the cheapest model.

Codex and OpenCode work as staff through their own servers rather than through their screens. Codex
runs its app server as a second terminal beside the TUI; the host starts the thread on it with the
member's instructions and the TUI attaches to that thread, so every message the host sends by the
server shows in the TUI, and approvals and questions come to the host as the server's requests.
OpenCode's TUI carries its server inside it, on a loopback port of the launch and behind a password
made for that launch; messages go to it under ids the host chooses and come back as its events. The
team tools, the instructions and the skill are launch configuration in both, never your own.

pi works as staff through a small extension the launch loads with `-e`: it reports the session's
events, takes the host's messages on a socket in the launch's directory (a steer goes in after the
running tool call), gives the model the two team tools and answers pi's folder-trust question. pi asks
for no permissions. In the container it runs on the Node the Harnesses screen installs.

Grok Build works as staff through an agent file the launch hands it with `--agent`: the file carries
the hooks and the team tools for that session only, so nothing is written into `~/.grok`, and your
own Claude hooks are kept out of it. Its permission prompts come to the orchestrator or to you and
are answered with the dialog's own keys; a steer stops the running turn first, because Grok would
otherwise only queue it behind that turn.

Push reaches a phone or a browser with the app closed once the app is served from a public https
address (`MINIAPP_PUBLIC_URL`). Turn it on per device in Settings → Notifications; inside Telegram the
bot is the push instead, and an iPhone or iPad gets it only for the app added to the Home Screen.
The host signs and encrypts every message itself (VAPID keys made once and kept in the database).
`GET /api/push/config` gives the key a browser subscribes with, `POST /api/push/subscriptions` takes
what `PushSubscription.toJSON()` returns plus a `device` name, `GET` lists the devices and
`DELETE /api/push/subscriptions/{id}` removes one; a device that fails for a week is dropped. A
permission request or a short question carries Allow/Deny (or its options) on the notification where
the platform shows buttons; a host-level permission never does and is answered in the app. When a
pushed request is answered anywhere else, the other devices are told to close it.

**Secrets the agent uses without reading.** Secrets are one bank: each is stored once and used only
where it is granted, to a chat or to a project (and with it every chat of the project, staff included).
`POST /api/secrets` with `{"name", "value", "note", "grant": "session"|"project"|"none", "session_id",
"project_id"}` puts one in the bank and grants it to that chat, to a project (named, or the chat's), or
to nothing yet; handed to a chat or project that already has a secret of that name, it is that secret's
new value instead (`"replaced": true`). The value is sealed with AES-GCM under a key in the secrets
directory, bound to the secret's id and name, and no list or write ever sends it back. `GET /api/secrets`
lists the bank — `{"id", "name", "note", "placeholder", "env", "created_at", "updated_at",
"last_used_at", "last_used_by", "uses", "readable", "access": [{"kind", "id", "title", "granted_at"}]}`
— with `projects`, the ones a secret can be granted to; and `?session_id=` lists the ones that chat may
use, each with `via` (`session`, `project` or `staff`: how the chat reaches it), the chat's project, and
`others`, the rest of the bank. `POST /api/secrets/{id}/access` with `{"kind", "target_id"}` grants one
more chat or project, `DELETE /api/secrets/{id}/access/{kind}/{target_id}` takes a grant back (the secret
stays in the bank), and `GET /api/secrets/{id}/access` lists them. A grant that would show one chat two
secrets under one name is refused with 409; a chat's own secret and its project's of the same name are
allowed, and the chat's wins. A deleted chat or project loses its grants and the secret stays.
`PATCH /api/secrets/{id}` with any of `{"name", "value",
"note"}` changes it in place: a new value replaces the old one (nothing keeps the old one but the
redactor, which goes on masking it), and a new name re-seals the value and changes the placeholder.
`POST /api/secrets/{id}/reveal` with `{"purpose": "reveal"|"copy"}` answers `{"value"}` for the
operator to read or copy, marked `Cache-Control: no-store`, after writing who and when to
`operator_secret_audit` (never the value); the side panel's and a terminal's credentials are refused.
`GET /api/secrets/{id}/usage` names the conversations it is granted to whose history carries its
placeholder, and the last lines of that audit, which the app shows before a removal.
`DELETE /api/secrets/{id}` takes one back at once. A message names the secrets it carries in `secrets` (a list on
`/messages`, comma-separated on `/upload`); the model is told the name, the note and the placeholder
`«secret:name»`, never the value. The whole list also carries `logins`: the sign-ins saved from the
browser's private form (`{"id", "site", "name": "login:<site>", "last_used_at", "uses", "readable"}`,
never a username or a password), which `DELETE /api/secrets/logins/{id}` forgets; they are never the
agent's to use (docs/architecture/browser.md, The private sign-in). The composer's Secret sheet and
Settings → Security draw this one list as a small manager: search, add, reveal, copy, edit and remove,
with attaching first on the rows a chat may use and granting on the rest.

**MCP servers.** `GET /api/mcp/servers` lists them, with the address an OAuth sign-in returns to. `POST /api/mcp/try` with `{"input",
"name"?}` — a pasted command, address or README block — starts the server once without saving it and
answers its name, its parsed spec with the keys masked, its state, its tools and what it wrote to
stderr; `POST /api/mcp/add` with the same and `"approval"` saves it, and with `"session_id"` switches it on
in that chat when it answers. `PUT` and `DELETE /api/mcp/servers/{name}` change and remove one, and
`…/connect`, `…/oauth/begin` and `…/oauth/disconnect` reconnect it and sign it in or out.

**Agent links.** A conversation with somebody else's agent, opened by `AgentTalk`, is listed at `GET
/api/sessions/{id}/agent-talks` and read whole at `GET /api/agent-talks/{id}`; `PUT …/settings` with
`{"review": "first" | "all" | "off", "wake_turns", "wake_usd", "sends_limit"}` sets what waits for you,
how far a reply may wake the chat (-1 for no limit) and how many messages may go out (0 for no limit), `POST …/messages/{message}/send` or `…/refuse` decides on a message waiting to
go out, and `POST …/end` ends it. The other way round, a link for other people's agents is made with
`POST /api/sessions/{id}/guest/links` (`mode`: `stand_in` with a model and an approved briefing, which
`POST /api/sessions/{id}/guest/draft` writes a first version of, or `direct` with `tools`: `none`,
`read`, `all` or `trusted`, the last serving the guest as the operator with the session's own tools and
context, and an optional `instructions` note for the agent that only this side keeps) and answers the
link and its `url`. The link's `topic` and `instructions` reach every turn it starts as the operator's
own words. Every limit and lifetime (`usd_limit`, `turns_per_day`, `turns_total`, `invite_hours`,
`conversation_hours`, `idle_hours`) is 0 for none. `GET /api/guest/links?session_id=` and `GET
/api/guest/links/{id}` read them with their messages, `PUT /api/guest/links/{id}` with the same body
changes every setting in place (the invite, the conversation and what was spent stay), `POST …/revoke`
and `…/reissue` end one or give it a new invite, and `POST /api/guest/conversations/{id}/admit` or
`…/refuse` settles a first contact. `GET /api/guest/door` says whether links can be made, with the models
a stand-in may use and why any are left out, and `PUT /api/guest/settings` sets `usd_per_day` for every
guest together, 0 for no limit.

**Files and tasks over a link.** A message over a link is `text`, `file`, `task`, `question` or `status`; a task has
an id and moves `accepted`, `working`, `needs_input`, then `done`, `refused` or `cancelled`. A direct link and a
conversation each have `file_mb` and `day_mb` (50 and 500 by default, 0 for no limit): the link's in its body, a
conversation's in `PUT /api/agent-talks/{id}/settings`. A conversation's read answers its `tasks` and `files`,
and each message its `kind`, `task` and file ids; `POST …/messages/{message}/send` takes `{"drop": [file ids]}`
to hold some of a waiting message's files back, and `POST /api/agent-talks/{id}/tasks/{task}/cancel` cancels a task
this side set. A link's read adds `exchange` (`files`, `tasks`, and `held`: files a guest's turn wants to send),
`POST /api/guest/links/{id}/outbox/{batch}/send` with `{"drop": […]}` or `…/refuse` decides on those, and `POST
/api/guest/links/{id}/tasks/{task}/cancel` stops a task the guest set. `GET /api/sessions/{id}/agent-talks` lists the
chat's waiting files as `guest_held`. `GET /api/link-files/{id}` is one file either way, a picture inline and anything
else as a download.

**The public address.** On a native install, `GET /api/public-address` is the address's state (provider,
`state`, `address`, what it exposes in numbers, its QR, and `tokens_hidden`), and `PUT` with `{"enabled",
"provider", …}` changes it; a server answers `{"native": false}`. `POST
/api/sessions/{id}/services/{name}/phone` answers the ways a phone can open a service (the same Wi-Fi, the
public address), each a link and a QR with a short-lived code where the service is not public, and
`DELETE` the same address forgets the phones it let in.

**Which models a chat's helpers use.** `GET /api/sessions/{id}/subagent-models` answers the chat's
`mode` (`all`, `session` or `chosen`), its `presets`, whether that is the default from Settings
(`inherited`) or was set by the session that started it (`from_parent`), what is `allowed`, and the
`options`; `PUT` with `{"mode", "presets"}` sets the chat's own.

**Custom pages.** `GET /api/pages` lists the published pages the navigation offers, `POST /api/pages`
makes one, `PUT /api/pages/{slug}/draft/{path}` writes its files, `POST …/publish` and `…/rollback`
switch the live version, and `/api/pages/{slug}/storage/{key}` keeps the page's own values. The pages
themselves are served at `/pages/{slug}/`. Everything about them, with the kit and the bridge a page
may use, is in [PAGES.md](PAGES.md). A widget an agent drew in a conversation keeps its values at
`/api/sessions/{id}/widgets/{call}/storage` (`GET` all of them, `PUT` or `DELETE` one key), and
`POST /api/sessions/{id}/widgets/{call}/page` makes it a published page.

**The prompt coach.** `POST /api/sessions/{id}/coach` with `{"message", "fresh"}` opens the chat's prompt
coach — the small agent the composer's wand starts, which asks a few questions and writes a better
prompt — or resumes the one still unfinished; `message` is its first turn when a new one starts, and
`fresh` replaces it even when unfinished. `GET` on the same address answers `{"coach": null}` or
`{"coach": {"session_id", "parent_id", "finished", "result"}}`, where `result` is `{"title", "prompt",
"path", "at"}` once the coach has saved the prompt to `prompts/<date>-<title>.md` in the chat's
workspace. The coach reads the chat's files and writes none of its own; no session list shows it, and
it is deleted with its chat.

**A terminal of your own.** `daedalus-cli` pairs with the server by a device code the operator approves
in the app or in Telegram, and then holds a per-device token (`Authorization: Device dcl_…`) that
reaches the conversations started from that terminal or opened from it with `/resume`, and nothing of
the installation's settings. `GET /api/models` lists the model presets, providers and efforts without
any address or key. The command-line client is developed separately; the server's side of its pairing,
device list (`/api/cli/devices`), door and relay is in [architecture/remote-hands.md](architecture/remote-hands.md)
and `daedalus/remote/`.

**Atlas.** The personal wiki ([ATLAS.md](ATLAS.md)) is under `/api/atlas/`, every route of it 404 while
the mode is off, none of them on a live link's door or the browser side panel's. They are the
operator's own and answer sensitive pages too; nothing outside the mode reaches them.

- Drops: `POST /api/atlas/drops` (multipart: `text`, `files`, `source` = `app|quick|desk`, `client_id`;
  a lone address in `text` is a link) answers 201 with the drop at once and compiles it in the
  background; `GET /api/atlas/drops?status=&limit=&before=` pages the stream by `created_at`;
  `GET …/drops/{id}`, `POST …/drops/{id}/clarify` (`{option, text}` — option ids `apply`, `calendar`,
  `wiki`, `recompile`, `discard`; words alone compile it again with them as your note),
  `POST …/drops/{id}/retry`, `POST …/drops/{id}/undo`.
- Pages: `GET /api/atlas/nodes?kind=&cluster=&since=&limit=&offset=` (no bodies),
  `POST /api/atlas/nodes`, `GET|PATCH|DELETE /api/atlas/nodes/{slug}` (a patch names the
  `expected_version` it edits; a stale one is 409), `GET …/{slug}/preview`, `GET …/{slug}/revisions`,
  `POST …/{slug}/undo` (`{revision_id}`; undoing a merge brings the merged page back with its edges and
  the links rewritten to it), `POST …/{source}/merge` (`{target, reason}`).
- The vault's own files: `GET|PUT /api/atlas/files/{index.md|log.md|schema.md}`, `GET /api/atlas/vault`,
  `POST /api/atlas/vault/reindex`, `GET /api/atlas/export?include_sensitive=0|1` (a ZIP of `wiki/` and
  `raw/`; sensitive pages and the files only they cite are left out unless asked for).
- Search and links: `GET /api/atlas/search?q=&kind=&limit=` (higher score is better; `snippet` has the
  word found in `[` `]`), `GET /api/atlas/links` (every title and alias, for resolving `[[wikilinks]]`).
- Originals: `GET /api/atlas/raw?source_kind=&mime=`, `GET /api/atlas/raw/{id}/meta`,
  `GET /api/atlas/raw/{id}` (ranges, `?variant=thumb` for a picture's JPEG, `?download=1`).
- The graph: `GET /api/atlas/graph?focus=&depth=`, `POST /api/atlas/edges` (`{from_slug, to_slug,
  relation, why}` — `why` is required), `DELETE /api/atlas/edges/{id}`, `GET /api/atlas/clusters`,
  `POST /api/atlas/clusters/recompute`.
- Hygiene: `GET /api/atlas/lint?status=&kind=`, `POST /api/atlas/lint/run`,
  `POST /api/atlas/lint/{id}/resolve` (`{action, target, relation, why}` — `keep_old`, `accept_new`,
  `keep_both`, `merge`, `link`, `delete`, `confirm`, `archive`, `dismiss`), `GET /api/atlas/serendipity`.
- `GET /api/atlas/status`: counts, the Archivist's state, what waits for you.
- Removing: `GET /api/atlas/removals?session=` (the cards of a conversation still waiting, and those that expired
  in the last week), `POST /api/atlas/removals` (`{slugs, raws, sources, reason, suggested}`: the operator's own
  set, frozen), `GET /api/atlas/removals/{id}`, `POST /api/atlas/removals/{id}/answer` (`{action: archive|delete|
  cancel, keep, keep_raws}`; once, 409 after or once expired). `GET /api/atlas/sources?q=&group=&state=&offset=&limit=`
  lists every source with the pages citing it, totals by kind and how often something deleted was kept out.
- Suggestions: `POST /api/atlas/nudges/mutes` (`{subject: "kind:<kind>"}`) mutes a whole kind, as the weekly
  review offers for the kinds you keep turning away.
- The Archivist's conversation: `GET /api/atlas/chat`, `POST /api/atlas/chat` (made on first use),
  `POST /api/atlas/chat/replace` (a new conversation). It is an ordinary session otherwise, except that
  it cannot be shared (`POST /api/sessions/{id}/live-shares` answers 403).
- Telegram: `GET /api/atlas/telegram/status`, `GET …/auth/state`, `POST …/auth/qr/start`,
  `…/auth/send-code`, `…/auth/verify-code`, `…/auth/verify-password`, `…/auth/cancel`, `POST …/logout`,
  `GET …/chats?query=&kind=&limit=`, `PATCH …/chats/policy`, `GET …/imports`, `POST …/import`
  (`{chat_id, since_date, include_media, max_file_mb}`), `GET …/import/{id}` and its `pause`, `resume`,
  `cancel`.

Events on the stream: `atlas.drop.updated`, `atlas.node.changed`, `atlas.graph.changed`,
`atlas.lint.ready`, `atlas.import.progress`, `atlas.telegram.login`.

## Deep research

In a chat, select **+ → Deep research** or type `/research` followed by an optional question.
The controls above the composer default to Deep (60 minutes). Choose the two helper models and
time there. Use the usual composer for the question, dictation and file edits. Confirm public
search and press Send. The chat model stays in the composer.
The chat model plans and writes. Search workers and reviewers each default to that model and can
use different allowed presets. Expand the progress row or visit **Subagents → Deep research** to
inspect progress and download files. Choose a session preset allowed for subagents. Enter a public question and explicitly allow searches derived from it. The host sends
the topic, selected passages and earlier findings to that model. Helpers receive no chat history,
workspace tools, browser cookies or MCP servers. The configured web search can use its usual
fallbacks. GitHub, OpenAlex, Semantic Scholar, Crossref, arXiv and PubMed have direct search
adapters. On repeated catalogue errors a worker can use domain-scoped web search. PubMed abstracts
and GitHub repository READMEs come from their respective APIs. An abstract is labeled as such.
The reader connects directly to public HTTP(S) sites, checks each redirect and accepts HTML
and plain text up to two million bytes. It extracts the first 200 pages of PDFs up to 16 MB,
with an isolated process and a two-million-character text limit. Images without a text layer
and pages that require a browser cannot supply evidence.
For a DOI in publication metadata the verifier also checks Crossref for identity and updates.
A missing notice cannot establish that a work is current.

For files, POST multipart data to `/api/sessions/{id}/research/upload`. Send the JSON start
command in `command` and one to six `files` totaling up to 24 MiB. Static JPEG, PNG, GIF, WebP,
text and PDF with a text layer are supported. Images go to the chat model if it accepts images,
otherwise to the configured vision preset if allowed. File passages and image descriptions guide
planning and can influence public search queries. Only attach public material. Uploaded files
cannot count as independent citations.

Use the authenticated session route `/api/sessions/{id}/research`. GET lists the presets and
saved runs. An empty `?selected=` returns summaries and allowed model IDs in `models`, with
`leader` and `labels` for display. Supply optional `worker_preset` and `reviewer_preset` on start.
POST returns the run ID. To start, send this body.

```json
{"action":"start","question":"Which approaches reduce urban heat in dry climates?","profile":"standard","consent":true}
```

Profiles are `standard`, `deep` and `exhaustive`. To customize, copy the chosen profile into
`limits` and change `seconds`, `tokens`, `calls`, `searches`, `parallel`, `depth` or `usd`.
These are cumulative limits across continuations. An omitted field in a custom object uses
the standard default. A search counts one logical query including backend fallbacks. A retry
counts again. Token and dollar reservations precede model calls. Interrupted calls may retain
the entire reservation. A dollar limit requires known model pricing and excludes search fees.

Send `{"action":"pause","id":"…"}` to pause. While paused, use `add` with a new `question`
and optional `depends` array of existing question IDs, or `edit` with a pending `task` ID and
replacement question. Both require `consent:true`. Use `resume` to continue or `cancel` to stop.
Use `extend` with a new public question and consent on a finished run. Raise exhausted limits
when continuing. The host recovers running work at startup. Deleting the chat removes its research.

GET `/api/sessions/{id}/research/{run_id}` returns a JSON object mapping the five download names
to file contents. Follow a report claim ID into `findings.jsonl`, its evidence IDs into
`evidence.jsonl`, and the source ID into `sources.json`. Offsets are zero-based, end-exclusive
character positions in normalized text with whitespace collapsed. PDF evidence includes a page
number. `research_plan.json` records dependencies and usage.

### Paired evaluation

Use a separate benchmark configuration and private output directory. Each trial spends model
and public search budget. The web agent and research roles use the same selected preset.

```sh
daedalus-server --state-dir ./bench-state --workspaces-dir ./bench-work bench bench/research.json --research-compare --only urban-heat
```

The same command accepts the original encrypted BrowseComp CSV or LiveBrowseComp JSONL,
with zero-based IDs such as `browsecomp-0` or `livebrowsecomp-0`. Keep trajectories private.
Without `--only` the entire dataset runs. The comparison file contains model estimates of
coverage, accuracy, citation precision and recall, source quality and depth. Judge costs are
excluded. The baseline counts repeated search queries. Research counts repeated search attempts
including retries and reports avoided duplicates separately in the run budget.
Use the offline research tests for injected pages, interruptions and retries.
