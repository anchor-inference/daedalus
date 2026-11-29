# Configuration

Secrets and machine facts live in `.env` (see `deploy/env.example`). Everything you may change at runtime lives in `config.toml` on the state volume and is edited from the app's Settings: presets and providers, the working rules of the system prompt, spend limits and balance thresholds, compaction, the scheduler, speech-to-text, the vision model, the web-search backend, and MCP servers:

```toml
[mcp.servers.filesystem]
transport = "stdio"
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "/srv/workspaces"]
description = "read and write files under the workspaces directory"

[mcp.servers.remote]
transport = "http"
url = "https://example.com/mcp"
headers = { Authorization = "Bearer ..." }
```

Every session starts with MCP servers off; the agent enables one with `McpEnable`, you toggle them in the app. A server is added in one step: paste its command, its address or the JSON block from its README into the field in Settings → MCP servers or in a chat's Details › MCP servers, press *Try*, and the server is started once without being saved, so you see whether it answers, where it runs, what it wrote to stderr and its tools before you add it. Added from a chat, it is switched on in that chat. The agent does the same with `McpAdd`, which also switches on a server that answers.

In Docker a stdio server runs inside the Daedalus container unless it is set to run on the host machine, where your `adb`, paired devices, signed-in CLIs and files are. The host terminal starts it there and carries its stdin and stdout back; natively the two places are the same machine:

```toml
[mcp.servers.phone]
transport = "stdio"
command = "npx"
args = ["-y", "@mobilenext/mobile-mcp@latest"]
location = "host"                        # "server" (the default) or "host"
```

The app's MCP settings offer the same choice per server. A host terminal installed before this needs updating once (`bash deploy/host-terminal.sh install` after the image is rebuilt); until then a server set to `host` fails with words that say so.

A call to an MCP tool is asked about first unless the tool says it is safe. With no setting, the tool's own annotations decide: one marked read-only runs, and one that may destroy something or reach the outside world is asked about — and so is one that says nothing, because the protocol reads a missing hint as "it may". A server's `approval` (`auto`, `ask`, `allow` or `deny`) decides all its tools at once, and `tool_approval` decides one tool by its name on the server, beating the server's setting. `deny` refuses every call without asking and keeps the server connected, so one tool can still be allowed by name:

```toml
[mcp.servers.notes]
transport = "stdio"
command = "notes-mcp"
approval = "allow"                       # a server you trust: none of its tools asks
tool_approval = { delete_note = "ask" }  # except this one
```

An operator rule in `[policy]` that names the tool with `action = "allow"` lifts the question as well. In one session, a question about an MCP tool also offers *Allow all from <server>* for 1, 2, 6 or 12 hours or the rest of the session; the grant ends on time, and the chat's Details › Allowed in this session lists it with the time left and takes it back.

Beyond the app's settings, `config.toml` holds the guard rails:

```toml
[limits]
max_iterations = 0           # cap on model calls per run (0 = none)
max_run_minutes = 0          # cap on active minutes per run (0 = none)
max_run_tokens = 0           # cap on tokens per run, every call counted (0 = none)

[tools.exec]
max_output_chars = 60000     # the most one tool call returns to the model
background_after_seconds = 120  # a foreground command still running this long becomes a background
                             # job (same process, output so far returned, its end wakes the agent)
sandbox = "off"              # off | workspace — bubblewrap: the filesystem read-only except this
                             # session's own directory, a private /tmp, its own PID namespace.
                             # Defaults to "workspace" on a native install where bubblewrap can
                             # actually run — installed is not enough, the machine has to allow the
                             # namespaces — and "off" everywhere else, a container included.

[tools.web]
download_max_bytes = 209715200  # the largest file WebFetch(save_to=…) writes into the workspace; a
                             # larger answer is cut off and nothing is kept

[tools.jobs]                 # what the watcher says about a background job that still runs; its
quiet_minutes = 15           # end is always reported. One "possibly stuck" note when its log has
max_hours = 6                # not grown this long, one "overdue" note past this age; 0 = never.
                             # Services (Exec service=true) and JobWait waits are spared both.

[tools.results]              # what happens to results the agent has moved past
fresh_count = 6              # the newest results, always shown whole
stale_max_chars = 2000       # head kept of an older result longer than this
trim_batch_chars = 40000     # trimmable excess that must build up before any trimming happens
trim_min_share = 0.25        # a trim must save this share of the request: a cut far back makes
                             # the provider write the whole conversation into its cache again
trim_window_share = 0.075    # and this share of the model's window (4 characters a token), so a long
                             # window trims seldom and in large steps

[tools.groups.browser]       # how a group of tools reaches a run: eager (always in the tool list),
load = "lazy"                # auto (while it fits), lazy (one catalogue line; the agent loads it with
                             # ToolSearch). Lazy by default: browser, self_development, scheduling,
                             # loop, docs, learning, mcp_oauth. Settings → Tools shows each group's
                             # cost and how often it was used; a session can choose its own mode.

[policy]                     # tool policy on top of the built-in rules (daedalus/host/policy.py)
egress_allow = []            # hosts the agent may reach without asking; empty = every host, logged
[[policy.rules]]
tool = "Exec"
pattern = "\\bpip install\\b(?!.*--user)"
action = "deny"              # deny | ask; an allow only lifts an ask, never a built-in denial
note = "no global installs"

[action_rules]               # how much of what it does in the world the agent decides alone (docs/POLICY.md)
levels = { message = "auto", publish = "auto", payment = "ask", delete = "auto", external_write = "auto", self_change = "auto" }
                             # auto | on_command | ask | handoff; only ever tightens the policy
review = ["message", "publish", "payment"]  # reviewed by a small model before they run at auto;
                             # on_command is always reviewed; a review that cannot answer asks you
review_preset = ""           # empty = a middle preset of the table
review_timeout_seconds = 20.0
injection_model = false      # also ask a small model whether a fetched page talks to the agent

[hooks]                      # operator scripts: JSON on stdin, exit 2 refuses (pre_tool), JSON on stdout rewrites
pre_tool = ""
post_tool = ""
run_finished = ""

[compaction]
preset = ""                  # a cheaper preset for the summariser; empty = the session's model
                             # a model that always reasons (Grok) takes 70-90 s per part, so a fast
                             # non-reasoning preset here also keeps the session from waiting on it
call_timeout_seconds = 90.0  # how long a streamed summariser call may stay silent before it counts
                             # as stalled and is asked once more; one still writing is never cut
parallel_calls = 12          # part summaries in flight at once; a rate limit halves it
background_share = 0.7       # at this share of the trigger the summary starts in the background,
                             # between turns; reaching the trigger then only adopts it (0 = off)

[self_change]
mode = "auto"                # auto | off | local | server — see docs/SELF-DEVELOPMENT.md.
                             # auto resolves at startup from the prerequisites actually present

[board]
wip_limit = 3                # tasks one agent (with its subagents) may hold in 'doing' at once
stale_hours = 6              # a 'doing' task whose session went quiet this long is handed back

[subagents.models]           # which presets a session's helpers may run on, unless the session chooses
mode = "all"                 # all | session (only the session's own model) | chosen (the list below);
presets = []                 # held for SubAgent, SpawnAgent and a Daedalus member hired from the session,
                             # and handed to each child as its own, so it cannot reach further.
                             # A chat sets its own in Details › Models for subagents, which wins over this

[subagents]
quick_models = []            # presets QuickAgent may run on, the first its default; empty = no QuickAgent.
                             # A fast model the agent hands mechanical work to (a browser job, a sweep
                             # of files) inside its own call, in its workspace and browser, never asking
                             # for approval. A chat sets its own in Details, under Models for subagents
quick_wait_minutes = 15      # a QuickAgent call past this stops the helper and returns its work so far

[harness]                    # command-line agents hired as staff
max_output_tokens = 64000    # one call's output ceiling for OpenCode and Claude Code members, whose
                             # defaults of about 32k cut a large file written in one call; 0 = theirs

[ops]
provider_retry_max_attempts = 6      # runs driven again after the provider failed one; 0 leaves it failed
provider_retry_base_seconds = 30.0   # the first wait; it doubles up to provider_retry_max_seconds
provider_retry_max_seconds = 600.0

[memory]
search_chats = true          # the agent may search and list your other chats (ChatSearch, RecentChats)
generate = true              # learn from your chats in the background, filing what lasts into entries
synthesis_preset = ""        # the memory model (background pass, "tell it what to change"); any preset,
                             # empty = opencode.deepseek-v4.1-flash when configured, else a cheap one
synthesis_usd_per_day = 0.5  # what memory's model calls may spend in a day; 0 = no background pass
paused = false               # keep memory but hand nothing to the agent and learn nothing new

[navigation]                 # where the app puts each destination; Settings -> Navigation edits it
pinned = ["inbox", "terminals", "page:dosing"]  # pinned at the top of the sidebar, in order; a phone's
                             # drawer is the same sidebar and shows the same rows
more = ["usage"]             # not pinned, in the More launcher's catalogue, in order within its group
hidden = ["voice"]           # never shown on any device; wins over the lists above
icons = { terminals = "bolt" }  # a built-in icon name in place of the item's own
                             # Every list empty is the shipped layout. An item is a screen name or
                             # page:<slug>; a place listed nowhere keeps its usual spot, and an id
                             # the app does not know (a removed page) is ignored where it is drawn.

[translation]                # talk to the agent in your language while it works in another
operator_language = "ru"     # what you write and read in; answers are translated into it
agent_language = ""          # what a session that never chose works in; "" = no translation.
                             # Each session picks its own from the composer's chip (EN ⇄ RU)
preset = ""                  # the translator's model; empty = the cheap helper preset
timeout_seconds = 120        # past this the original is shown, marked; a turn never waits on it

[agent_settings]             # what the agent's SettingsChange may apply without asking
auto_apply = ["navigation", "answer_language", "compaction"]
                             # every other section waits for your Apply on a card in the chat and in
                             # the notifications; this section itself always does. Credentials, policy,
                             # action_rules, self_change, ops, webhooks, the sandbox and the browser's network wall are
                             # never the agent's to change (daedalus/host/agent_settings.py)
proposal_hours = 24          # a change nobody answered expires and the agent is told

[atlas]                      # the personal wiki (docs/ATLAS.md); Settings -> Atlas edits it
enabled = true               # off: every /api/atlas route answers 404, no Atlas tool is offered and the
                             # mode leaves the menu at once; the vault and its rows stay. A host that
                             # started with it off starts the mode at its next start
compile_preset = ""          # the model that files a drop; empty = the cheap helper preset. With no
                             # model at all a drop is kept as one page and waits for your yes
compile_effort = ""
vision_preset = ""           # reads a dropped picture; empty = the one [vision] names
vision_effort = ""
concurrent_drops = 2         # drops compiled at once (1-8); a Telegram import of thousands queues behind it
max_file_mb = 25             # the largest file a drop takes
max_drop_mb = 100            # all the files of one drop together
max_pdf_pages = 300          # pages of a PDF whose text is read; the file is kept whole
max_page_mb = 5              # the largest web page a dropped link is copied from
picture_edge = 2048          # a picture is scaled to this long side before a model reads it
clarify_below = 0.8          # a drop, or an Archivist write, less sure than this waits for your answer
nightly = true               # the nightly hygiene: duplicates, orphans, conflicts, stale pages, clusters
nightly_hour = 3             # local hour it starts
stale_days = 180             # untouched this long while a live page links to it = stale
serendipity_count = 2        # forgotten pages brought back each night; 0 = none
```

Atlas keeps its vault in `atlas/` on the state volume and needs nothing in `.env`, except to read your
Telegram account: `DAEDALUS_TG_API_ID` and `DAEDALUS_TG_API_HASH` (also read as `TELEGRAM_API_ID` and
`TELEGRAM_API_HASH`) are the `api_id` and `api_hash` of your own account from my.telegram.org. They can
be typed into Sources → Telegram instead, where they are stored encrypted with the session. The session
is sealed with a key Atlas makes in the secrets directory (`atlas-fernet.key`); losing that key means
signing in to Telegram again, nothing else.

A refused call comes back to the agent as an error. `refused by policy` is final; `needs the operator's approval`
carries a key you grant once with `/allow <key>` in chat or the *Allow once* button in the app.
