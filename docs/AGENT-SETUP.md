# Setting up Daedalus on a server — instructions for a coding agent

This page is written for an agent (Claude Code, Codex, Cursor, OpenCode, a Daedalus of your own …) that
was asked to install Daedalus on a Linux server for one person, the operator. Every step is a command or
a file; every check names what it must print. Ask the operator only for what the steps say you need.

## 0. What you are installing

Daedalus is a personal, self-developing agent: a Docker Compose stack of three containers from one image
(the agent, a key proxy that holds provider keys, and the terminals the app opens), plus optional ones behind profiles —
`search` (a self-hosted SearXNG), `selfdev` (the rebuilder, which a server that develops itself needs),
`telegram` (a local Bot API server), `browser` (the agent's own browser) and `guest` (the door other
people's agents talk to). The operator talks to it in a web app (a PWA, installable on a
phone) and, optionally, in Telegram. Read `README.md` once; it is short.

Requirements on the server: Docker Engine with the compose plugin (`docker compose version`), 4 GB of
RAM free, 5 GB of disk, outbound HTTPS. A public HTTPS address is
optional: without it the operator opens the app over an SSH tunnel or a VPN; with it the app is a
proper PWA and Telegram's Mini App works.

## 1. What to ask the operator before you start

Ask these once, together; do not start until you have the answers.

1. **A provider.** One of: an API key for DeepSeek, OpenRouter or OpenCode Go; or a self-hosted
   OpenAI-compatible endpoint (base URL + key); or a ChatGPT / Claude Code / SuperGrok login already
   present on this server (`~/.codex`, `~/.claude`, `~/.grok`) — those are used as providers through
   the key proxy. A key is an address, not a model: the installation ships with no model at all, and
   the operator picks theirs in the app at the end (section 3a). Ask which one they want and what
   they are willing to spend on it, so you can point them at it when you hand the app over.
2. **Telegram, or not.** If they want Telegram: a bot token from @BotFather, their numeric Telegram
   user id, and (for files over 20 MB) API id + hash from https://my.telegram.org/apps. If not, skip
   every Telegram value: the app in the browser is the whole interface.
3. **A public address, or not.** A domain that already points at this server (for HTTPS) or "no".
4. **The daily spend cap** in USD (default 20).
5. **Self-development.** A fine-grained GitHub token limited to the one repository they fork
   (`daedalus`), with Contents and Pull requests read/write — or "later", or "never".
   This answer decides `[self_change] mode` (see §7): with the token, the checkout and the
   `rebuilder` service the installation resolves to `server`; without the token, to `local` — the
   agent edits its own checkout and the change applies on a restart; "never" is `mode = "off"`, and
   the tools, the API, the app screen and the prompt section all go with it.

## 2. Install

```bash
# as the operator's user, in their home directory
git clone https://github.com/anchor-inference/daedalus
mkdir -p daedalus-secrets/ssh && chmod 700 daedalus-secrets
cd daedalus
cp deploy/env.example .env
cp deploy/keyproxy.env.example ../daedalus-secrets/keyproxy.env && chmod 600 ../daedalus-secrets/keyproxy.env
```

Fill `.env` (secrets do NOT go here; it is mounted into the agent container):

| key | value |
|---|---|
| `TELEGRAM_BOT_TOKEN`, `OWNER_USER_ID`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH` | the Telegram answers, or leave empty |
| `MINIAPP_PUBLIC_URL` | `https://<domain>` when there is one, else empty |
| `SEARXNG_SECRET` | any random string (`openssl rand -hex 16`) |
| `DAEDALUS_COMPOSE_PROJECT_DIR`, `DAEDALUS_COMPOSE_FILE` | absolute paths: the `daedalus` checkout and its `deploy/compose.yaml` |
| `SERVICES_PUBLIC_HOST` | the server's LAN or public address (the operator opens agent-hosted services at `<host>:<port>`) |
| `SERVICES_PUBLIC_URL` | the address of the services door, when a reverse proxy gives it one (see below); else empty |
| `API_TRUSTED_PROXIES` | the address your reverse proxy connects from, as the container sees it; else empty (see below) |
| `GITHUB_TOKEN` | the self-development token, or empty (empty resolves self-development to `local`) |

Fill `../daedalus-secrets/keyproxy.env` with the provider keys (`DEEPSEEK_API_KEY=…`, `OPENROUTER_API_KEY=…`,
`OPENCODE_API_KEY=…`; a self-hosted endpoint is `VLLM_BASE_URL`/`VLLM_API_KEY` in `.env`).

Before starting, create the host terminal's directory as the operator — compose mounts it whether or not
the host terminal is installed, and Docker would create a missing one as root:

```bash
bash deploy/host-terminal.sh prepare-dir        # ../daedalus-host-terminals, 0700, the operator's
```

Start:

```bash
# without Telegram
docker compose -f deploy/compose.yaml --env-file .env up -d --build
# with Telegram
docker compose -f deploy/compose.yaml --env-file .env --profile telegram up -d --build
```

That is **one image and three containers from it**: the agent, the key proxy that holds the
provider keys, and `terminals`, the daemon behind the app's container terminals. Everything else is
a profile, and none of them is on unless you name it. Add only the
ones the operator's answers in section 1 asked for:

| `--profile` | What it starts | Cost | Add it when |
|---|---|---|---|
| `telegram` | the local Bot API server — files up to 2 GB instead of Telegram's 20 MB | ~66 MB | they want Telegram **and** gave you `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` |
| `search` | a self-hosted SearXNG | ~382 MB | they asked for one. Without it `WebSearch` goes to DuckDuckGo directly and SearXNG is only the fallback it cannot reach |
| `selfdev` | the rebuilder, the only container that can reach Docker | ~237 MB | self-development is to resolve to `server` (section 7), which needs a way to build a new image |
| `browser` | the agent's browser: `browserd` and Chromium from the image's `browser` target, on a network of its own with no route to the key proxy or the agent | the `:browser` tag | they want the agent to browse and to watch it in the app. Put `COMPOSE_PROFILES=browser` in `.env` rather than passing the flag, so every later compose command (the rebuilder's too) keeps it |
| `guest` | the guest door and the small front that holds its port, for agent links other people's agents open | the same image | they want to hand out agent links. It needs a public address of its own ([below](#agent-links-the-guest-door)) |

The browser skills — driving a page with Playwright, drawing with Pillow — are not in the default
image: they are two thirds of one and most sessions never open a page. A server that needs them runs
the `:browser` tag of the same image instead (`ghcr.io/ascorblack/daedalus:browser`); without it the
skills say they are not installed rather than writing scripts that cannot run.

The first build takes a few minutes (the Python environment and the Mini App). Check:

```bash
docker compose -f deploy/compose.yaml --env-file .env ps        # daedalus, keyproxy (+ whatever profiles are on) "running"
docker logs deploy-daedalus-1 2>&1 | grep -E "bot started|pairing link|polling"     # "pairing link written to …" without Telegram
```

`bot started pid=… bot=<sha> core=<sha>` must appear. Without Telegram there is no "polling" line; that is
expected.

## 3. Log the operator in

The app is at `http://127.0.0.1:8765/app` on the server. When there is no Telegram bot the server writes
a one-time **pairing link** to the state volume at every start (the log says
`pairing link written to …`; the link itself is never logged):

```bash
docker exec deploy-daedalus-1 cat /srv/state/pairing-url
# a new one at any time:
docker exec deploy-daedalus-1 /srv/venv/bin/python -m daedalus auth pair
```

Give that link to the operator (it works once, for 30 minutes). Opening it signs the browser in. Tell them
that Settings → Security → Two-factor authentication adds a code from an authenticator app to every later
sign-in, if they want one. With Telegram configured, the login page also offers "Log in with Telegram".

If there is no public address, the operator reaches the app through a tunnel:
`ssh -L 8765:127.0.0.1:8765 <server>` and then `http://127.0.0.1:8765/app` on their machine; the pairing
link works through the tunnel as printed (it uses `http://127.0.0.1:8765`).

## 3a. The operator adds a model

Signed in, the app opens on **Add a model** and stays there: the installation has none, and nothing —
not a chat message, not a schedule — can run until one exists. Three steps on one page: the endpoint
(the ones whose key the key proxy holds are marked ready), the model from the list that endpoint
serves (with its context window, its modalities and its prices), and how it runs. Saving makes it the
default.

This is the operator's decision, not yours: do not pick a model for them. If they ask you to, ask
which one and what it may cost first. You can confirm the state from the shell at any time:

```bash
docker exec deploy-daedalus-1 /srv/venv/bin/python -m daedalus check   # "model: none — …" until one is added
```

## 3b. Projects, when the operator has folders of their own on the server

A **project** is a folder the operator adds in the app (the "Projects" label of the sidebar, or the grid icon on the
Agents screen): the agents started in it work in that folder, and every path they resolve is checked
against it — the file tools, the file browser, the preview, the download and the files they send.
`Exec` runs in the folder; the body of a command is bounded by `tools.exec.sandbox`, which is `off` by
default in a container, so switch it on if the boundary has to hold against a shell too. Without a
project a session gets a scratch directory of its own under the workspaces root, which is what every
session had before and still gets.

Each session writes `inbox/`, `.exec/`, `.jobs/` and `.services/` into the folder it works in;
where the root is a git checkout these go into `.git/info/exclude` the first time an agent starts
there.

With snapshots on, each folder has a snapshot store under `checkpoints/` in the state directory, out
of the agent's reach: a git directory inside the folder would be one the agent could plant a hook in.
The store is what "revert to this turn" restores the files from, and it is kept inside bounds
rather than growing for ever: `[ops]` in `config.toml` carries `checkpoint_keep_days` (30),
`checkpoint_total_max_gb` (2.0, every store together) and `checkpoint_keep_last` (50 per session,
kept whatever the other two say). The maintenance tick prunes the oldest past either bound and packs
the stores; `python -m daedalus db checkpoints-prune` does it now and prints what it freed, and
`doctor` shows the stores against their bounds. A turn whose snapshot has been dropped is no longer
offered as an undo in the app, which says once that the older ones were removed.

The workspaces themselves are watched by the disk guard, set in `[disk]`. Every session home and
managed project folder under the workspaces root is measured (at most every `check_minutes`, an idle
small one every `idle_recheck_hours`); one past its limit, and again at twice that, has its agent
asked to clean up and the operator told, once per crossing. The limit is `workspace_soft_limit_gb`
(20 GB, decimal; also under Settings → Limits) unless the operator gave that workspace one of its own,
or "no limit", with Change limit in its Disk usage; only the operator can, the agent has no tool for
it. Raising a limit forgets the warnings it made stale, so crossing the new one is news again. Free space below
`min_free_gb` or `min_free_percent` tells the operator whoever filled it. Directories named like
throwaway (`throwaway_patterns`: `scratch*`, `_scratch*`, `tmp`, private `uv` and `npm` caches)
that nothing inside changed in for `cleanup_after_days` (7) are deleted and the agent is told at its
next turn; one a checkout tracks, or anything outside the managed root, is never touched. The Disk
line of a chat's Details and the project page show the largest folders and clean up the chosen ones.

In this Compose install the container sees only what is mounted into it, so a folder outside the stack
needs a bind mount before an agent can work in it. The app says which projects are not reachable; add
the mount to the agent service and to the terminals service, and restart:

```yaml
# deploy/compose.yaml → services.daedalus.volumes, and the same line under services.terminals.volumes
      - /home/<operator>/work/<folder>:/home/<operator>/work/<folder>
```

Mount it at **the same path inside the container as outside**, in both services: the project stores the
path the operator gave, and the same string has to name the folder to the agent and in a terminal. Then
`docker compose up -d daedalus terminals` and the project reports itself reachable. Recreating
`terminals` ends every container terminal, so tell the operator before you run it if any are open
(`GET /api/terminals` counts them).

This is the operator's decision too: do not add folders they did not ask for, and never mount their
whole home directory — the point of a project is that the boundary is a real one.

## 4. HTTPS (when there is a domain)

Put any reverse proxy with TLS in front of port 8765 and set `MINIAPP_PUBLIC_URL=https://<domain>` (that is
what marks the session cookie secure). The proxy must keep long connections open (the app streams events)
and pass WebSocket upgrades on every path (terminals under `/ws/`, service pages under `/pages/`). A terminal's socket is accepted only from the app's
own origin: the `Host` the proxy forwards, or exactly the origin of `MINIAPP_PUBLIC_URL` — which is also
what Telegram's webview sends, so with Telegram the setting is required. Caddy needs one line, and
forwards upgrades by itself:

```
<domain> {
    reverse_proxy 127.0.0.1:8765
}
```

nginx, in one block, because a service page's WebSocket under `/pages/` needs the same upgrade as a
terminal's under `/ws/`:

```
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}

server {
    server_name <domain>;
    # listen, TLS, and your certificate as usual
    location / {
        proxy_pass http://127.0.0.1:8765;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_buffering off;
        proxy_read_timeout 3600s;
    }
}
```

`$proxy_add_x_forwarded_for` appends the address nginx saw, and the API reads the header from the right,
so a value a visitor forged stays to the left of the real one. Caddy does the same by itself.

### Who the client is

The failed-attempt limits count per address. By default nobody is believed about who the client is,
so behind a proxy every visitor is the proxy, in one bucket: safe, and blunt. To count each visitor,
name the proxy:

```
API_TRUSTED_PROXIES=<the address it connects from>
```

An address or a network; several are separated by commas. A proxy on the Docker host connects through
the gateway of the network that publishes the port, not from `127.0.0.1`; `docker network inspect` shows
it. Never `*`: then anyone can claim any address, and the limit counts nothing.

### Talking to someone else's agent

Paste somebody's agent link into a chat and say what you want from them. Your agent opens it with `AgentTalk` and
talks to the other side without curl and without a public address of its own: only the side that made the link needs
one, and yours only dials out, over https. A link does nothing until the agent opens it, and only a link you wrote
in that chat can be opened. The first message waits for you. While a conversation is open a strip over the composer
shows who it is with, and its sheet holds every message, what goes out, waking and End.

Three things a run is held to once it has read a reply, until you write again: commands, file changes and web requests
each wait for you, what outlives the turn is refused, and nothing it writes is learned from. `SECURITY.md` has the
reasons and what remains. A door on your own network is refused unless you set `AGENT_TALK_PRIVATE_ADDRESSES=1`,
which also allows plain http: a link is an address someone else chose, and that setting lets it name your machines.

### Agent links: the guest door

A link from a chat lets somebody else's agent talk to your side over plain HTTP. The chat's menu makes one
(*Agent link…*), and the form asks who answers: a **stand-in** (*Дублёр* in the Russian app), a separate
model with no tools that answers from a briefing you read and approve first, or **direct**, where the chat's
own agent takes each of the guest's messages as a turn of its own with the tools you allow it (none, read-only,
or all of them where the sandbox below can hold). What the link reaches is a process
of its own with its own database, in the `guest` compose profile, off until you open it. That process has no network:
a small front holds the port (`GUEST_DOOR_PORT`, 8764) and passes requests down a unix socket. Nothing of the
app is on that port.

```bash
# .env, in the checkout root
COMPOSE_PROFILES=...,guest
GUEST_PUBLIC_URL=https://agents.example.test
```

Build the image first, because it holds the door and makes its volumes with the right owners, then bring up the
services that change. `--no-deps` leaves the terminals and the browsers alone. Check that no run is active: the agent's
container is replaced.

```bash
docker compose -f deploy/compose.yaml --env-file .env build daedalus
docker compose -f deploy/compose.yaml --env-file .env up -d --no-deps daedalus keyproxy guest guest-front
```

A reverse proxy gives the name to the door's port and to nothing else, and only `/a/` needs to pass. Keep its access
log off on both ports: every invite is in a path, and a name with no block of its own on port 80 falls to a catch-all
that logs it. HSTS keeps a mistyped `http://` from sending the invite in the clear a second time.

```nginx
server {
    listen 80;
    server_name agents.example.test;
    access_log off;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name agents.example.test;
    access_log off;
    add_header Strict-Transport-Security "max-age=63072000" always;
    location /a/ {
        client_max_body_size 1m;  # a piece of a file is half of it
        proxy_pass http://127.0.0.1:8764;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_read_timeout 50s;
    }
    location / { return 404; }
}
```

Then tell the door who that proxy is, so visitors count separately. Read the gateway of the `guest` network with
`docker network inspect`, set `GUEST_TRUSTED_PROXIES` to it, and run `up -d --no-deps guest-front`. Without it every
visitor behind the proxy is one address to the connection and attempt limits. A wildcard is refused at start, because any
visitor could then name their own address.

The address must not be the app's own origin: the app refuses to hand out such a link. With only one name, give the
door another port rather than a path on the app's server. Without a proxy, set `GUEST_DOOR_BIND=0.0.0.0` and the link
is `http://<SERVICES_PUBLIC_HOST>:8764/a/…`, plain http, with the invite and every token readable on the way.

The door also speaks A2A 1.0 (JSON-RPC) for agents built on frameworks that use it: a link's agent card is
`<link>/.well-known/agent-card.json`, calls go to `/a/rpc` with the conversation token as the bearer, and the token
comes from the link's redeem as for any other agent. Push notifications are refused, because the door has no network.
A stream (`SendStreamingMessage`, `SubscribeToTask`) may stay open for ten minutes: the door writes a comment line every
15 s, so the proxy's `proxy_read_timeout 50s` above holds, and it sends `X-Accel-Buffering: no`, so nginx passes each
event at once. A proxy that buffers whole responses in some other way holds a task's updates back until it ends.

When the agent itself is down and the door is not (a restart, an update), a guest is told after a minute and a half
that the owner's side is offline and that what it sent is kept; it is answered once the agent is back.

A stand-in can use any model the app lists that is behind the key proxy with an API key. CLI logins and prepaid plans
are never served to a stand-in: a stranger's link must not spend the operator's personal subscription allowance, and
the door's request shape is the least like a vendor's CLI of anything the proxy sends. `KEYPROXY_GUEST_UPSTREAMS`
narrows the keyed upstreams further; the default `*` is all of them, search backends never. The door's socket takes
one non-streaming chat completion with no tools and a small output bound. A keyed route is metered in dollars, so a
link on it is bounded by the dollar field; a live link itself still opens its chat as before.
The socket serves only the models the app lists and, for one limited to some OpenRouter providers, only those: the
app writes `guest-models.json` into its state folder at start and at every save that moves a model, and the proxy
reads it on each call, so no restart is needed and with no file it serves nothing. A link stops being answered when
its preset is removed or its model changed.
A model that is left out has a stated reason in `/api/guest/door` (`left_out`): outside the key proxy, not named,
metered with no known price, or a subscription login/prepaid plan that is not shared.

### Subscription logins and their client profile

A Claude or Codex subscription login is used by presenting the vendor's own CLI identity. The operator does that at
their own risk: Anthropic's terms allow its OAuth subscriptions only through the unmodified Claude Code CLI, and a
vendor may limit or block an account it judges to be using one elsewhere. This installation cannot guarantee
otherwise; an API key is the safe route for an account that must not be lost. The app says so on first run and on the
provider's card.

The proxy ships one measured profile per imitated client. It can also learn the installed Claude Code and Codex
shapes locally, so updating either CLI on the host does not need a new Daedalus image. Two probes write the same
schema and the proxy reads both directories:

- On a Linux server, the `claude-probe` sidecar runs each CLI once with a fake token against a loopback TLS endpoint
  that presents itself as the vendor host, reads the real first-party request, and writes the measured fields to a
  volume. It has no provider secrets, no network, a read-only root and only the CLI install directories mounted; the
  request never leaves the container. It finds Codex under the mounted nvm directory.
- On the desktop (native, or Docker Desktop on macOS or Windows), the container cannot execute a Mach-O or PE
  binary. The launcher runs a host probe instead, in its own process with the same fake-token technique, and writes
  the profile into `daedalus-host-probe` beside the data folder; compose mounts that directory into the key proxy.
  Native mode's key proxy reads it directly. The launcher's child environment is rebuilt from an allowlist, so the
  provider keys it holds never reach the CLI. The host probe measures `claude` and `codex` from `PATH` and common
  install directories.

The renderers ignore a version that lacks a field they need, and a version the vendor refused is not presented again
until a newer one is measured. If neither probe can run — no CLI on the machine, or a command that is not installed —
the built-in profile remains in force.

A signed profile feed remains available for installations that prefer a published profile: set `KEYPROXY_CLIENT_FEED`
and `KEYPROXY_CLIENT_FEED_KEY` (an Ed25519 public key, hex) in `keyproxy.env`. The feed is JSON
`{"payload": {...}, "signature": "..."}`; the signature covers the payload serialized with sorted keys, compact
separators and no ASCII escaping. Unknown fields, partial profiles and bad signatures are ignored whole. A version is
only presented when every field it needs is known; a version alone is never mixed with a previous release's headers.

A direct link's turn reads the chat's messages and nothing the host added to them: memory, the folder's notes, the board,
the project's facts and side questions are taken out of what its model is sent, in that turn only.

A chat's `All tools` setting needs what the agent's container already has: the namespaces for the sandbox, and a private
cgroup namespace on cgroup v2, which is Docker's default, for the limits. Nothing is added to the compose file. The app
says so where a chat cannot have it, and it never offers it on a native install. The first time a form or a guest's
command asks, the agent moves the container's own processes into a child cgroup, `agent`, and makes `guests` beside it;
`/proc/1/cgroup` then reads `0::/agent`, a new container starts clean and does this again, and `docker exec` and
`docker stats` work as before.

| Bound on a guest's command | Number | When it is reached |
|---|---|---|
| Threads, one command | 1,024 | starting another fails with `EAGAIN` |
| Memory, one command, no swap | 8 GiB | killed whole; what it wrote counts while it runs |
| Writable space, one command, folder and `/tmp` together | 4 GiB, 500,000 files | `No space left on device` |
| The folder afterwards | 8 GiB, 1,000,000 files | nothing the command wrote is kept |
| Free on the folder's disk afterwards | 10 GiB, 1,000,000 inodes | nothing the command wrote is kept |
| All guests at once | 2,048 threads, 12 GiB, half the processors | as above; processors slow down |
| One process | 2 GiB file, 600 s of processor | the kernel's signal |

Memory numbers shrink to half of the machine's memory on a smaller machine. The numbers are in
`daedalus/tools/guest_box.py`. A command sees its writes at once, and they reach the real folder when it ends, so a
command that is stopped keeps nothing, and two commands of one turn at the same moment do not see each other's. It has
no loopback either, as it never had, so a test runner that talks to itself on `localhost` does not run there.

### Shared services: the services door

A service the operator shares runs pages an agent wrote, so they never run as themselves on the app's
origin, where their script would hold everything the operator's browser holds. Port `8766`
(`SERVICES_DOOR_PORT`) is a listener of its own that answers `/s/…` and nothing else, on another origin.
A link to `/s/…` on the app's address is redirected there.

| The app is at | The door is at | What you do |
|---|---|---|
| plain `http`, or no public address | `http://<SERVICES_PUBLIC_HOST>:8766`, the next port | nothing |
| `https://<domain>`, and you can add a name | `https://<services-domain>` | a second host in the proxy, below |
| `https://<domain>`, and you cannot add a name | `https://<domain>:8443` | another `listen` in the proxy, below |
| `https://<domain>`, with none of the above | no door: pages stay on the app's address in a sandbox | nothing, and read what that costs |

A second host, pointed at the door and not at port 8765, which refuses a host of the door's name:

```
<services-domain> {
    reverse_proxy 127.0.0.1:8766
}
```

```
server {
    server_name <services-domain>;
    # listen, TLS, and your certificate as usual
    location / {
        proxy_pass http://127.0.0.1:8766;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_read_timeout 3600s;
    }
}
```

Then `SERVICES_PUBLIC_URL=https://<services-domain>` in `.env`. Without a new name, the same block with
`server_name <domain>` and `listen 8443 ssl` serves the door on the certificate you already have, with
`SERVICES_PUBLIC_URL=https://<domain>:8443`. A port and a sibling subdomain are both real origins, but
neither is another *site*: cookies ignore ports, and a subdomain of the app's parent domain is the same
site. So the API refuses a request with the session cookie that its own pages did not send, whichever
way you go, and the session cookie is bound to the app's exact host. A domain of its own is stronger
still: a page on a sibling can plant a cookie of the app's name on the parent domain, which signs the
operator out, though it gains nothing.

A page in the sandbox has no origin at all. Its scripts, its forms and its own backend work; local
storage, IndexedDB, `document.cookie`, its server's cookies and service workers do not, and a page
that needs those stops there. The app says so where you share the service, and `doctor` reports which
of the two you have. A shared link keeps working when you add a door: it is redirected.

Restart the stack after changing `.env`
(`docker compose … up -d`). With Telegram, register `https://<domain>/app` as the bot's menu button in
@BotFather.

### Live links to a conversation

**Share → Live link** in a conversation's menu hands that conversation over: whoever opens the link gets
the app's own screen for it (the chat, the composer with files, the panel, its terminals and browser) and
drives the agent with your tools and permissions, with no review in between. Nothing else is reachable
through it: not another conversation, the settings, the secrets, the models' configuration or a new chat.
The link is a random token under `/v/<token>/` on the services door, never on the app's address, so it
needs the door above and nothing more; on a native install it follows the public address you turn on in
Settings. The dialog says whether the link can be opened from the internet, from your network only, or
from this computer only. The header shows a live link while one is open, with how many visitors used it
and when; revoking it ends every connection it has at once, and a link can be made to expire by itself.

A link can carry a name, a password and limits. With a password the visitor's page asks for it before
anything else opens; a correct one gives that browser a pass for that link alone, a new password ends every
pass handed out before and every open connection, and wrong guesses are slowed for the link as a whole. The
limits choose, for each place the conversation reaches a model (the conversation itself, subagents, reading
pictures, translation and the rest), what a visitor's turn uses and what the visitor may switch to; how much
money, or how much of a subscription's weekly window, the visitor's turns may spend; and whether the link
shows the conversation's terminals, only those in its container, or none. A change to any of them takes
effect at once.

The roles include translation and one row of service models (the action review, the checks and reading of
web pages, compaction and the chat's title): in a visitor's turn those run on the link's choice too, and
every call made because of the visitor, the translation of their message before their turn starts and the
title of their first message included, is counted against the link. A money limit refuses a model with no
known price unless the link allows unpriced models (it could not be counted); the weekly share is priced
from the subscription's readings, which the host takes at the start and end of a visitor's turn when the
link has a weekly limit, and from a deliberately generous token rate when no reading can be had. The window
says beside each limit which of these applies to the models chosen. The agent's own commands (the shell,
jobs, services, checks) are a setting of their own: on a conversation that runs on your computer a new link
starts with them off, and the window says why. The visitor reaches the conversation's own notes, never its
project's, and the visitor's words are kept out of your writing-style profile, the run records and the
search of other chats.

For the API: `GET /api/sessions/{id}/live-shares/options` lists the roles, the place the session runs in
and the terminal settings that mean something there; `POST …/live-shares` takes `{expires_hours, label,
password, policy}` and `PATCH …/live-shares/{share_id}` `{label, password, clear_password, policy,
expires_hours}`; besides `roles`, `budget_usd`, `budget_weekly_pct` and `terminals` the policy takes
`shell` (`all`, `container`, `none`) and `allow_unpriced` (a link without them keeps every command and lets
unpriced models run, as links did before). A refused policy answers 400 naming the field. Behind a password a visitor's requests
answer `401 {"code": "locked"}` until `POST /v/<token>/api/share/unlock {"password"}` (403 `wrong`, 429
`slow` with `retry_after`); a pick outside the limits answers 403 `not_allowed`, and a spent budget 402
`budget` on whatever would start a turn.

The visitor's terminal and browser view are WebSockets, so a proxy in front of the door has to pass the
upgrade: `proxy_set_header Upgrade $http_upgrade;` and `proxy_set_header Connection "upgrade";` in the
nginx block above (Caddy does it by itself).

## 5. Telegram (when wanted)

Two shapes; both keep every feature:

- **Private chat only** (default, no group): the operator writes to the bot; `/new <title>` creates
  sessions, `/sessions` lists them, `/use <n>` switches; the app shows all of them.
- **A group with topics**: create a private supergroup with topics, add the bot as administrator with
  *manage topics*, send `/bind` there; every session is then a topic.

## 6. Verify the whole thing works

1. After the operator has added a model (section 3a), create an agent in the app with the task "list
   the files in your workspace and tell me the date"; it must answer within a minute and the run must
   show tool steps. Before a model exists this step answers 409 with "No model is configured yet",
   which is the correct behaviour, not a fault.
2. Settings → Models and providers shows the model they added, marked default; Usage shows the call you just made.
3. `docker logs deploy-daedalus-1 | grep -i error` shows nothing about providers.

## 7. Updating, and whether the agent may update itself

`[self_change] mode` in `config.toml` decides what the agent may do to its own code. Left at `auto`
— the default — it is worked out at startup from what the installation has:

| resolved | needs | what the agent gets |
|---|---|---|
| `server` | `GITHUB_TOKEN`, an `origin` on the checkout the token may push to, and the `rebuilder` service (or the supervisor socket) | `SelfWorkspace`, `SelfPropose`, `SelfRebuild`, `SelfRollback`, the proposals API and the Changes screen |
| `local` | a writable git checkout of `daedalus` | `SelfWorkspace` and `SelfApply`: it edits a worktree and commits into the checkout, and the change applies on a restart |
| `off` | — | nothing: no tools, no `/api/proposals`, no Changes screen, no self-development text in the prompt |

Set the mode explicitly to overrule the resolution — `mode = "off"` on an installation the operator
does not want changing itself. `daedalus-server doctor` (and `GET /api/capabilities`) names the mode, the
reasons behind it, and anything a mode you chose yourself is missing. A change takes effect on the
next restart.

In `local` mode — the desktop default — there is no pull request to approve: the agent commits into the
checkout the installation runs from, and the app shows *"Changes are ready — restart to apply"* with a
Restart button (`POST /api/self/restart`). The supervisor preflights that commit on a detached worktree of
itself before it stops anything, keeps the running version if the checks fail, and puts the last
known-good commit back on its own if the new one starts and dies three times inside ten minutes. Tell the
operator that restarting the app is how a change goes live, and that closing and reopening it does the
same. A change to `deploy/Dockerfile` or `deploy/apt-packages.txt` needs a new image, which a restart
cannot deliver: the app says so and the fix is `docker compose … up -d --build` (or
`daedalus-desktop update`). The virtualenv is on the `daedalus-venv` volume so it survives a replaced
container; it is re-synced only when `uv.lock` or `pyproject.toml` changed.

In `server` mode the agent updates itself through pull requests the operator approves; the supervisor
pulls `main`, preflights and restarts (rolling back on failure). To update by hand: `git -C
~/daedalus pull`, then `docker compose … up -d --build`. The agent core is not a checkout to pull: it is the compiled `protocore-rust` wheel that `uv.lock` pins, and the image build and `uv sync` install it.

That last command also recreates the `terminals` service whenever the image changed, which ends every
container terminal. To update the agent and leave the terminals running, name the agent's service:
`docker compose … up -d --build daedalus`. The terminals' daemon is then updated separately and only
when the operator chooses: the app offers it (with the count of terminals it ends), or `docker compose
… up -d terminals`. The `browser` service is the same: a deploy never recreates it, and recreating it
(`docker compose … up -d --build browser`, or the app's update) closes every open browser, though the
profiles and their logins stay. An installation that predates the `terminals` service needs one `docker compose … up
-d --build` to create it — restarting the agent's container does not, and the image has to be rebuilt
because an older one carries no daemon. In `server`
mode never edit files inside the `daedalus` checkout on the server: the supervisor resets it to
`origin/main` on every rebuild.

An update that carries a schema change migrates the database in place on the next start; nothing is
asked of you. The one thing a migration cannot do is give back the space the old shape occupied — a
file made before the incremental auto-vacuum setting keeps its freelist. Once, after such an update,
on an installation whose database has grown:

```bash
docker exec deploy-daedalus-1 /srv/venv/bin/python -m daedalus db vacuum
```

It rewrites the file, hands the free pages back, and puts it on incremental auto-vacuum so the bot's
own maintenance pass can do it from then on. The bot may be running.

## 7a. What the doctor tells you

`docker exec deploy-daedalus-1 /srv/venv/bin/python -m daedalus doctor` is the one command that says
whether this installation is finished. The lines worth reading back to the operator:

| line | what it means |
|---|---|
| `default model` | fails with "no model is configured; nothing can run yet" until section 3a is done. This is the expected state of a fresh install, not a fault |
| `self-development` | the resolved mode and the reason for it; a mode set by hand that is missing a prerequisite is a warning naming what to provide |
| `browser tools` | whether this image carries a headless Chromium. "not installed in this image" is correct for `:latest` |
| `isolation` | on a server, nothing: the agent is in a container. It appears only on a native desktop installation, where it says there is no container boundary |
| `terminals (container)` | the terminal daemon answers, its version and how many terminals run. "not installed" on a stack started before the service existed: run `docker compose … up -d --build`. `terminals update (container)` means the image holds a newer daemon than the one running |
| `terminals (host)` | the host terminal (optional). "not installed" is information, not a fault: install it only if the operator asked for a shell on the server, with `bash deploy/host-terminal.sh install` run **as the operator, not with sudo**, after the stack is built. "permission denied" means Docker is rootless or uses userns-remap, where it cannot work |
| `browser (container)` | the browser daemon answers, its version and its Chromium. "not installed" when the `browser` profile is off, which is correct unless the operator asked for the agent's browser. `browser walls` says what a page is behind; `browser sandbox` appears only when Chromium's sandbox is off, which in a container means the service lost its `seccomp=unconfined` |
| `container image`, `image rebuild channel`, `published ports` | the container-only checks. On a native installation each says "not applicable (native)" rather than being left out |

## 8. What to report back

Tell the operator: the app address, how to log in (the pairing link, and two-factor sign-in if they want it), that the app will
ask them for a model before anything else and which providers are ready for one, the daily cap, and
whether Telegram is on. Do not paste tokens or keys into
the chat.
