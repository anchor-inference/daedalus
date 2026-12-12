# Daedalus on your own machine

**Daedalus** is a desktop application for Windows, macOS and Linux: install it like any other, open
it from the Start menu, Launchpad or the application menu, and it sets itself up in its own window —
it lays out the repository it came with, asks the handful of questions the installation needs,
writes the environment files — and then runs the agent one of two ways and shows the app in that same
window.

It is two programs in one installation. The **application** (`Daedalus.exe`, `Daedalus.app`,
`daedalus`; Electron, in `shell/`) is the window, the menu entry, the icon and the notifications.
The **launcher** beside it (`daedalus-desktop`; Go, in this folder) is the engine: the setup, the
runtime, the agent's supervisor, the update manager. The application starts the launcher as a
background process of its own — no console window on any system — and shows what it serves; the
launcher is also the command line, for everything below that a terminal does.

**The first run asks which**, and the choice is written next to the data and never asked again
(`--mode docker` / `--mode native`, or `DAEDALUS_MODE`, answers it from a script):

| | Native | Docker |
|---|---|---|
| **What it needs** | nothing | Docker Desktop (macOS, Windows) or Docker Engine with the compose plugin |
| **What runs the agent** | a process under the launcher, out of a private folder of pinned, checksummed binaries | a container from one published image, with its own filesystem and its own network |
| **First run downloads** | **nothing**: the code, the runtime and every package come inside the application ([the seed](#the-seed)); a launcher without one, built from source, downloads 103 MB on Linux x86-64, ~96 MB on macOS, ~148 MB on Windows | **114 MB** to pull the runtime image — 478 MB once unpacked, measured before LibreOffice and the office libraries joined it (up to about half a gigabyte more unpacked) — plus Docker itself, which is a ~600 MB application with a multi-gigabyte VM disk behind it |
| **On disk** | 245 MB of runtime in the user's cache folder (73 MB of it a wheel cache you can delete), 390 MB for the whole installation | 478 MB of image, plus the volumes |
| **Start to app** | **24 s** from an empty folder on a Windows 11 desktop, whatever the line (37–126 s when it downloaded), **4.3 s** warm | the image pull, then seconds; Docker Desktop itself must be up first |
| **Browser** | `daedalus-desktop install browser` — both Chromium builds into the runtime's `browsers/` ([the agent's browser](#the-agents-browser)) | `COMPOSE_PROFILES=browser`: the `browser` service from the `:browser` tag of the same image, sharing every layer below the last |
| **Isolation** | **no container boundary** — `Exec` runs as you, behind the policy rules ([the isolation, honestly](#the-isolation-honestly)) | a command that goes wrong stops at the container's edge |

Neither is the "real" one. Docker buys a wall; native buys weight and speed, and
[Native mode](#native-mode) says exactly what the wall was doing and what still stands without it.
Nothing is ever installed system-wide either way, and Docker is never installed for you.

Everything is shown in the application's own window — the launcher's setup and progress pages
first, the app once it answers — and nothing in the browser. A link in the app that leaves this
machine opens in your browser; everything on this machine stays in the window.
[The window](#the-window) has the rest.

The application is about 230 MB to download on Windows and Linux and 400 MB on macOS: Electron's own
Chromium, and [the seed](#the-seed) — the code, the runtime and the packages a first run would
otherwise download (about 115 MB for one system; the Mac carries both of its own). In Docker mode
everything that runs is in containers; in native mode the launcher lays the runtime out into a folder
in the user's cache location and runs it from there.

## Get it

From the [releases page](https://github.com/anchor-inference/daedalus/releases) (the tags beginning
with `desktop-v`):

| Machine | File | How |
|---|---|---|
| Windows 10 and 11, x86-64 | `Daedalus-Setup-x64.exe` | Run it: Next, Install, Finish. It installs for you only, into `%LOCALAPPDATA%\Programs\Daedalus`, with no administrator; Daedalus is in the Start menu and on the desktop, and *Run Daedalus* on the last page opens it. |
| macOS 12 and later, Apple Silicon and Intel | `Daedalus-macOS.dmg` | Open it and drag **Daedalus** onto **Applications**. |
| Debian, Ubuntu and their relatives | `Daedalus-linux-amd64.deb`, `Daedalus-linux-arm64.deb` | `sudo apt install ./Daedalus-linux-amd64.deb`, or open it with the software centre. Daedalus is in the application menu, and `daedalus` on the PATH. |
| Any other Linux | `Daedalus-linux-x86_64.AppImage`, `Daedalus-linux-arm64.AppImage` | Make it executable (`chmod +x`, or *Properties → Allow executing*) and open it. |

**Neither the Windows installer nor the macOS application carries a paid code signature** — there
is no Authenticode certificate and no Developer ID — so each system warns once:

- **Windows**: SmartScreen says *Windows protected your PC*. Choose **More info → Run anyway**. Only
  the installer asks; the installed application opens normally.
- **macOS**: the application is signed ad-hoc, and macOS refuses the first opening of a copy that
  came through a browser ("Apple could not verify…"); since macOS 15 the right-click *Open* no longer
  gets past it. Open it once, then **System Settings → Privacy & Security → Open Anyway**. Or in
  Terminal: `xattr -dr com.apple.quarantine /Applications/Daedalus.app`. Only the first opening
  asks.
- **Linux** asks nothing. An AppImage on Ubuntu 24.04 and later runs without Chromium's sandbox,
  because the system forbids the namespaces it needs to an AppImage; the `.deb` keeps the sandbox
  (it installs the AppArmor profile that allows them).

**Checking what you downloaded.** Every release lists every file in `SHA256SUMS`, signed by the
project's release key; the application and the launcher check that signature on every update they
install. The installer you downloaded yourself is checked by you, once: [SIGNING.md](SIGNING.md)
shows how. The key's fingerprint must read

```
f75fa5a293fdd55b36c794f4787f7af8646e4dac95e19d74e6288e55c357c285
```

the SHA-256 of the key line `RWTfU1OT+iSFoaxGzNfGzkwHdVs2o8WmnCzBUo/LBUw2L4ssGN4xYx/2` (minisign key id
`A18524FA935353DF`), published here and in every release's notes.

### From a terminal

One line on macOS and Linux installs the same application into a folder of your choosing — no
browser, no administrator — after checking the release's signature and the download against
`SHA256SUMS`, and unpacks it into `./Daedalus`:

```sh
curl -fsSL https://raw.githubusercontent.com/anchor-inference/daedalus/main/desktop/install.sh | sh
```

On Windows, the same in PowerShell (run on Windows by the release workflow's tests):

```powershell
irm https://raw.githubusercontent.com/anchor-inference/daedalus/main/desktop/install.ps1 | iex
```

Both take the newest release GitHub does not flag as a pre-release, a release candidate's tag
(`desktop-v1.0.0-rc.1`) included, and print the release key's fingerprint before they install
anything. `DAEDALUS_DIR=/somewhere/else` puts it elsewhere. Run over an installation that already
has data, neither script replaces anything itself: the launcher's `upgrade` does it — the installed
one, or, for a launcher older than that command or too old to read the release's tag (0.25.0 and
before, given a candidate's), the one just downloaded — after a yes and with the data protected
first (a kept copy of the data folder on Linux with ext4, a checked backup elsewhere), and it rolls
back on failure.
[UPDATES.md](UPDATES.md) has the whole of it.

The archives they fetch — `daedalus-desktop-windows-amd64.zip`, `Daedalus-macOS.zip`,
`daedalus-desktop-linux-<arch>.tar.gz` — are on the releases page too, and are the same application
unpacked. On macOS unzip with Finder or `ditto -x -k`, not with `unzip`, which drops the bundle's
symlinks and leaves an app macOS calls damaged.

### From an installation made before the application

Launchers before the application kept the data in `data/` beside themselves. Such an installation
upgrades into the application the usual way (its `upgrade`, or the one-liner over its folder), and
the first start of the application moves `data/` into the per-user folder below — a rename, nothing
copied, refused while anything still uses it. A `DATA-MOVED.txt` in the old folder says where it
went.

Installed fresh with an installer, the application starts with an empty data folder. To bring an
older installation's data in, close Daedalus and run, from a terminal,

```sh
daedalus-desktop import /path/to/the/old/folder        # the folder with data/ in it, or data/ itself
```

(`& "$env:LOCALAPPDATA\Programs\Daedalus\daedalus-desktop.exe" import C:\path\to\old\folder` on
Windows, `/Applications/Daedalus.app/Contents/MacOS/daedalus-desktop import …` on macOS). It is the
same move, and refuses the same way.

## What happens on the first run

1. A page opens and asks **Docker or native**, with what each costs written next to it. A machine
   with a running Docker is offered Docker; a machine without one is offered native, because the
   alternative there is installing a whole application first. In Docker mode the client is then
   looked for in the places the installers put it — a program started from Finder inherits a PATH
   with none of them in it — and without it the launcher says what to install and waits there. In
   native mode nothing is checked, because nothing is expected.
2. The repository is unpacked into the folder from the copy the application carries — the
   tree of the release's own commit ([the seed](#the-seed)) — or, by a launcher with no such copy,
   fetched as a GitHub tarball of `main`, and committed there — with `git` running inside the agent's
   own image in Docker mode, and with the runtime's own git in native mode. The checkout is a real local history with
   no remote — an update is the next commit on top of it. The agent core is not a checkout: it is a
   versioned wheel pinned in the checkout's `uv.lock`, installed with the other dependencies.
3. The application's window shows the launcher's page (`http://127.0.0.1:8770`, or any free port):
   a short wizard with Daedalus beside it — how it runs, a model, Telegram
   (optional; without it you use the app in that window), speech, search, the advanced settings, a
   summary, and the start itself. There is no spending cap until you set one in the app, in
   Settings → Limits. The page is in English or Russian; the switch is in its corner and the choice is
   remembered.
4. **Docker:** the image is pulled (or built, if there is no published image for your platform),
   the stack comes up, and the same window moves to the app. One image, two containers from it: the
   agent, and the key proxy that holds the provider keys.
   **Native:** the runtime is taken from the seed and checked (downloaded where there is none), the
   environment is built from the checkout's own lock file out of the packages the seed carries,
   offline, and the launcher starts the supervisor and the key proxy as its own child
   processes. Same two programs, same key file, no container between them and the machine.
5. **The app asks for a model, and that is the last step.** A key is an address; which model runs on
   it — and what it costs — is yours to pick, so the installation ships with none. The app opens on
   *Add a model*: choose the endpoint, choose a model from the list it serves (its context window,
   its modalities and its prices are shown), save. Nothing runs before that, and everything does
   after it. Later ones are added the same way from Settings → Models.

**In Docker mode, closing the launcher does not stop anything**: the containers are
`restart: unless-stopped` and come back with the machine, and the launcher's page is only a remote
control. **In native mode it does stop the agent**, and that is deliberate rather than a setting: a
container is visible in `docker ps` and has a restart policy of its own, while a supervisor started
by the launcher is an ordinary process with nothing above it and no window to say it is there, and
an agent you cannot see is one you cannot stop. A run in flight is not lost — the supervisor gives
the bot 25 seconds to drain, the run is snapshotted, and it picks up where it left off on the next
start.

Opening the application a second time does not start a second one. It brings the first window to
the front, hands it the link it was opened with if it was opened with one, and exits. It finds the
first by `data/launcher.json` — the port that launcher's page really got and the token it minted —
and never by a fixed port.

### The ports choose themselves

Nothing on this machine has to be cleared out of the way for Daedalus. The window is told the
app's address by the launcher, a `daedalus://` link is resolved against the installation's own
settings, and the agent reads its ports from the environment the launcher gives it — so a port that
another program (an older Daedalus, a dev server, anything) already holds is moved off, not fought
over:

| | default | in |
|---|---|---|
| the app and its API (`API_PORT`) | 8765 | both modes |
| the key proxy (`KEYPROXY_PORT`) | 3201 | native |
| the supervisor (`DAEDALUS_SUPERVISOR_PORT`), where it listens on TCP | 8769 | native, Windows |
| the agent's services (`SERVICES_PORT_RANGE`) | 8100–8119 | both modes |
| the services door (`SERVICES_DOOR_PORT`) | 8766 | both modes |
| the guest door (`GUEST_DOOR_PORT`) | 8764 | both modes; Docker's `guest` profile runs it, natively the launcher does, on loopback only |
| the remote door (`REMOTE_DOOR_PORT`) | 8767 | native, on loopback only; what the tunnel shows of the whole app |
| the home network door (`REMOTE_LAN_PORT`) | 8763 | native, on every address, and only while Settings → Public address opens the app to the home network |
| servers in a container terminal (`TERMINALS_PORT_RANGE`) | 8120–8139 | Docker |
| the launcher's own page | 8770 | both modes |

- **A first setup** writes the defaults where they are free and a free port near each one where
  they are not (or one the system hands out, when nothing near is free). A range moves as one
  block to a block that is wholly free.
- **Every start** checks the ports in `data/.env` again before anything listens. One that something
  else has taken since moves the same way, is written back, and the launcher's log says which port
  moved, from where, to where and why. The other program is never stopped or signalled.
- **A port is kept once chosen.** The default coming free again does not move the installation
  back: the browser keeps what the app stores per address, and moving it for nothing would cost the
  window its drafts and settings. A port you write into `data/.env` by hand is yours, and is kept
  for as long as it is free.
- **What is the installation's own is not "something else".** Natively, what a launcher that died
  left running is stopped first; a bot whose supervisor died first is recognised by the boot id it
  answers with, keeps its port, and the start refuses as it always did — moving away from it would
  put two bots on one database. In Docker mode a port the project's own running containers publish
  is theirs; if compose cannot say what it runs, the ports are left as they are.
- **The services' range natively** moves only when nothing in it is left: the agent skips a port
  that is taken anyway, and a service left running from an earlier start keeps its address.
- **The launcher's page** does not need a record at all: when 8770 is taken it listens wherever the
  system lets it, and the window, a second start (`launcher.json`) and the agent's own sealed ports
  all read where it ended up.

## The pages

The launcher serves three pages of its own, on the loopback address and nowhere else.

- **The questions** (`/setup`) — a wizard of eight steps, every answer of which the launcher acts
  on:
  - *How it runs* — on this machine or in a container, with a badge that says whether Docker answers
    here.
  - *Model* — one of three: an API key (DeepSeek, OpenRouter, OpenCode, OpenAI, Anthropic; written
    to `daedalus-secrets/keyproxy.env`, which only the key proxy reads), a CLI you are already signed
    in to (Codex, Claude Code, Grok — found the way the app finds them: the CLI's own status command,
    else the login file the key proxy serves it from), or a local / OpenAI-compatible server. For
    the last, the launcher itself asks the address you typed for its models — no redirect followed,
    nothing else asked — and the one you pick becomes the app's default model through the key proxy
    (`KEYPROXY_UPSTREAM_LOCAL` and `KEYPROXY_KEY_LOCAL` for the proxy, `DAEDALUS_LOCAL_MODEL` for the
    app). In Docker mode a loopback address is written as `host.docker.internal`, which is where the
    proxy's container finds your machine.
  - *Spending* — US dollars a day, enforced by the supervisor and by the proxy.
  - *Telegram* — the bot token, your id, the API id and hash; skippable.
  - *Advanced* — the language; the ports, chosen automatically, with the app's port shown and
    fixable (a fixed port is named in `DAEDALUS_FIXED_PORTS` and a start stops rather than moving
    it); the data folder, shown read-only — it is chosen when the launcher starts (`--data`), and an
    existing one is brought into a new folder with `daedalus-desktop import`; start at login, per
    user (a `~/.config/autostart` entry on Linux, a LaunchAgent on macOS, the `Run` key on Windows),
    which the status page turns off again; the browser component (the `browser` extra natively, the
    browser image's compose profile in a container); and voice (off; local, the `speech` extra; or
    cloud, through your OpenAI key).
  - *Summary* — every line goes back to its step. *Start* follows the launcher's own start and its
    *Open* button opens the app in the window.

  Opened again (*Change the configuration*), the wizard starts from what is in force. A stored
  secret is shown as its last four characters and kept unless something is typed over it.

  The stage is three.js (MIT, `ui/assets/setup/vendor/Three-LICENSE.txt`) and the type is Geist
  (SIL OFL 1.1, `ui/assets/setup/fonts/Geist-OFL.txt`), both carried in the launcher: the page
  loads nothing from the network. Without WebGL the same wizard runs over a still picture, and a
  system set to reduce motion gets cross-fades instead of the acts.
- **The wait** (`/progress`) — where a start has got to: the steps of the mode you are in, ticked off
  as they pass; under them the one thing that is moving — an archive downloaded or unpacked with its
  megabytes, its total and a percentage, uv's own lines while the environment is built — and one line
  of the launcher's own commentary. The bar is the moving thing's: determinate whenever its size is
  known (the runtime archives are pinned, so their sizes are known before the first byte), and
  indeterminate otherwise. When nothing has moved for three seconds the page says *Still working* and
  for how long, so a long step never looks like a hung one. A failure becomes one calm card with the
  button that tries again.
- **The status** (`/status`) — what is running, the buttons the command line has, and the log behind
  a summary.

Both languages are complete: every line of every page is in a table in `i18n.go`, and a key in one
language and not the other fails a test rather than leaving an English sentence in a Russian page.
The choice is written to `data/lang` beside `data/mode`, so the next start opens in it. What the launcher is
doing is a sentence in the same language, chosen by the stage it has reached, and its own running
commentary sits under that in monospace, shown as what it is: the same words that go to the
terminal. A failure the launcher recognises — no network, Docker not answering, a port taken, a full
disk — is a sentence too, with the program's own text kept behind *What happened*.

<p align="center">
  <img src="../docs/screenshots/launcher-setup-en-1440.png" alt="The launcher's first screen: the setup wizard's welcome, with the companion, the choice of language and how long setup takes" width="100%" />
</p>

Pictures of all three, in both languages, at a window's width and a phone's, are in
`docs/screenshots/launcher-*.png`; `tests/browser/launcher_shots.py` renders them against an
invented installation and checks there that a language switch loses nothing that was typed.

## The folder

What the installation owns is one folder per user, apart from the program — the installers replace
the program, and nothing they do touches this folder:

| | The data folder |
|---|---|
| Windows | `%LOCALAPPDATA%\Daedalus\data` |
| macOS | `~/Library/Application Support/Daedalus/data` |
| Linux | `~/.local/share/daedalus/data` (`$XDG_DATA_HOME/daedalus/data`) |

Not Documents: on Windows that is very often a OneDrive folder, and a folder of git checkouts and a
live SQLite database under a sync client is one whose files are locked and rewritten behind the
agent's back. `--data DIR` names another folder for a terminal command.

```
data/
  daedalus/               the bot checkout; deploy/compose.yaml runs from here
  daedalus-secrets/
    keyproxy.env          provider keys (0600) — outside every checkout; who can read it is below
    ssh/                  keys and config for hosts the agent may reach; may stay empty
  .env                    what compose interpolates and the agent container reads; the ports the
                          installation chose for itself are kept here
  compose.desktop.yaml    the launcher's override: the published image, Telegram made optional
  launcher.json           the running launcher's port and token (0600) — how a second start finds it
  scheme.txt              which executable daedalus:// links are registered to, for a launcher on its own
```

In **native mode** the same folder also holds the data a container would have kept in volumes:
the database, the sessions and the workspaces are files here. What can be rebuilt — the runtime —
and this machine's own state live outside it, so that an update copies and protects only what
cannot be rebuilt ([UPDATES.md](UPDATES.md#the-runtime-lives-outside-the-data-folder) has where, per
platform):

```
  data/
    mode                    docker or native, written once and read on every start
    state/                  the database, the sessions, the pairing links, the known-good history
    workspaces/             one per session

  <runtime>/                ~/.cache/daedalus/<key> on Linux; …/Daedalus/Runtime beside the data elsewhere
    uv/uv                   the installer for everything below it
    python/                 the CPython uv manages, for this installation only
    envs/<digest>/          the environment the agent runs in, one per lock file of the checkout
    bin/rg                  what Search uses
    git/                    MinGit — Windows only; elsewhere git is the machine's own
    node/  browsers/        extras, fetched on demand
    cache/                  uv's wheel cache; safe to delete, and the next sync refills it
    installed/              which version and which hash each tool was unpacked from

  <local state>/            ~/.local/state/daedalus/<key> on Linux, …/Daedalus/State beside the data elsewhere
    logs/                   launcher.log (the launcher under the application), upgrade.log, and the
                            supervisor's, the key proxy's and the terminal daemon's output
    pids/                   the records of running children
    ptyd/run/  ptyd/state/  the terminal daemon's endpoint and token (sealed), its journal of agent writes
    browserd/               the browser daemon's endpoint and the agent's browser profiles (sealed)
    browserd-user/          the user browser daemon's endpoint and token, for your own Chrome (sealed)
    browser-extension/      the Chrome extension you load unpacked, refreshed in place on each release
    browser-connector/      the wrapper Chrome starts the bridge through (and its manifest on Windows)
    deskd/                  the desktop daemon's endpoint, its configuration, the operator's token
                            and the audit of what the agent did on the screen (sealed)
    supervisor.sock         the supervisor's socket
```

The window's own state — its caches, where it was, its log `logs/shell.log` — is Electron's, in
`%LOCALAPPDATA%\Daedalus\Shell`, `~/Library/Application Support/Daedalus/Shell` and
`~/.config/Daedalus`.

This is the layout a server install has, which is why the repository's compose file runs against it
unchanged. Provider keys are deliberately not in `.env`: that file is mounted into the agent
container, and the key proxy's file is not.

An installation made before the core became a wheel also has a `protocore-exp/` folder, the core's
old checkout. Nothing reads or updates it any more; it is left in place on purpose, since it may hold
work of your own, and can be deleted by hand once you have no use for it.

To use a fork, set `DAEDALUS_GIT_REMOTE` before the first run: the image is pulled from the fork
owner's namespace as well, so a fork's code never runs upstream's image. A fork that publishes no
image has nothing to pull, and the first start builds it locally instead. The remote must be a GitHub
repository — the checkout is fetched from `codeload.github.com`, not cloned.

### The launcher runs the Python from the published branch, so releases go Python first

The launcher is a binary; the supervisor and the key proxy it starts are `launcher/supervisor.py` and
`deploy/keyproxy/proxy.py` **out of the checkout it fetched**, which is the published branch and not
the tree the launcher was built from. So a launcher built from a branch whose Python has not been
published yet pairs with code that does not have that branch's fixes, and the two disagree silently:
the launcher passes `KEYPROXY_HOST=127.0.0.1` and a proxy that predates that variable binds every
interface anyway.

A first run from the seed is the exception: its checkout is the commit the launcher was built from,
so the two agree from the start. The next update moves it to `main` like any other. So is the first
start after an installer was run over an older installation: a checkout older than the release is
moved to the release's commit, with its environment and the app, before anything starts
([UPDATES.md](UPDATES.md#an-installer-over-an-older-installation)).

Release in the order **checkout → launcher**: publish the Python to the branch the launcher
fetches first, and cut the `desktop-v*` tag afterwards. Where the two must be able to disagree —
they always can, since the checkout moves on `update` — the Python side is written to fail safe on
its own: the key proxy binds the loopback interface unless something asks it for more, and a base URL
persisted against a container's address is migrated to this machine's on start rather than trusted.

Double-clicked from Finder there is no terminal to read, so the launcher's page opens in the browser
first and everything — the progress, a Docker that is not installed or not started, and the buttons
to try again — is on it. The launcher keeps serving that page whether the start succeeded or not;
closing it leaves the containers running.

## Projects

A project is a folder of your own — a repository, a directory of documents — that you add in the app
(Projects in the rail, the grid icon on the Agents screen). The agents you start in it work in that
folder: every path they *resolve* is checked against the project root and one that leads out of it is
refused — the file tools, the file browser, the preview, the download and the files they send you,
all at the one point that turns a path into a place. `Exec` runs **in** the folder and is bounded by
whatever bounds a command here: the sandbox where one is switched on, and the policy rules where it
is not (see [What the agent may do](../README.md#what-the-agent-may-do)). Several agents share one
project and see the same files. An agent started without a project still gets a scratch directory of
its own, as before.

A session writes five directories into the folder it works in — `inbox/`, `.exec/`, `.jobs/`,
`.services/`, and `.checkpoints/` when snapshots are on. Where the project root is a git checkout
they are added to `.git/info/exclude` when the first agent starts there, so they stay out of your
`git status` and out of a `git add -A`; they are yours to delete whenever you like.

`GET /api/projects` reports, per folder of each project, whether it is reachable from inside the
running process (`reachable`), whether it may be written (`writable`), and who could ever work in it
(`reach`: every agent, only what runs in a host terminal, or nothing yet). A project can have several
folders; they are added, locked read-only and removed in the project's settings.

**In Docker mode a project is also a bind mount, and that is the one place this mode is visibly
heavier than native.** The agent container sees only what is mounted into it, so a folder that is not
mounted is a project whose files are simply not there — which is what `reachable: false` says. The
launcher is what closes that gap: once the stack is up it asks the app which container folders of
its projects it cannot see and puts each of them in `data/project-mounts`, one path per line, which it splices into
the agent service's `volumes` in `data/compose.desktop.yaml` every time it writes that file. It then
says so on its page. **It does not restart anything by itself** — a restart takes the agent away from
whatever it is doing — so **Stop** and **Start** are what mount the folder, and until you press them
the project keeps saying it is not mounted.

If the launcher cannot reach the app or cannot write the file, it prints the entry to add by hand,
which is the same entry.

The entry is the folder mapped to **itself** — the same absolute path inside the container as outside:

```yaml
services:
  daedalus:
    volumes:
      - /home/you/work/bakery:/home/you/work/bakery
```

Same path on both sides, because the project stores the path you gave and that one string has to name
the folder from inside the container and from outside it. Read-only (`:ro`) is a supported choice and
is reported back as `writable: false`; the agents of that project can then read it and not change it.
Nothing else about the project lives in compose: the name, the root and the settings are in the
database, and the mount is only how the container comes to see the folder.

In native mode there is no container and nothing to mount: a project is reachable the moment it is
added.

## The window

The window is the application's: Electron, with its own Chromium, the same on all three systems —
which is what Discord, VS Code and the other chat applications do, and why it is the size it is.
Nothing depends on a web view the system may or may not have (WebView2, WebKitGTK), and nothing is
ever shown in your browser: the launcher's pages and the app are on loopback and stay in the window;
a link that leaves this machine opens in your browser; a page cannot open files, custom schemes or
anything else through the system.

The window remembers its size and place, and opens on a screen that is still there. Closing it keeps
Daedalus running in the background — the launcher, the agent, its agent links, contacts and public
address all stay up — when there is a tray to bring it back from (below). Where the desktop shows no
tray (plain GNOME without the AppIndicator extension, a session with no bus) closing it quits unless
**Keep running in the background when the window is closed** is on in **Settings → Desktop app**;
with it on there, opening Daedalus again brings the window back (a second start only shows the
running one), and Quit is in that settings section, in the File menu (Ctrl+Q) and `daedalus --quit`.
Quitting in native mode stops the agent first, as below, and the links and contacts go offline with
it; in Docker mode the containers keep running. A native installation that makes an agent link or
has contacts while closing would quit says so under the link and the contacts, with a button that
turns the background on. The menu is the standard one on macOS — without an Edit menu ⌘C and ⌘V would do
nothing — and hidden on Windows and Linux (Alt shows it), with the same edit, zoom and reload
commands and their shortcuts.

A page in the window can do two things a browser cannot, through the application: choose a folder on
the machine (a project's root, with the system's own dialog), and know it is in the desktop
application. The launcher's status page uses the second for its **Install and restart** button.

**No console window, anywhere.** On Windows the launcher is a console program (so that it is also the
command line), and the application starts it with its console hidden; every program it starts in
turn — git, uv, the supervisor, the daemons — shares that hidden console or gets a hidden one of its
own. Its output goes to `launcher.log` in the local state's `logs/`. What you need to see is in the
window: the progress, the failures, and if the launcher cannot start at all, a page saying why with
a button to its log.

`daedalus-desktop` started on its own — from a terminal with no command, or by an older shortcut —
opens the application beside it instead of starting a second launcher. Run it with a command for the
command line. A launcher built from source, with no application beside it, shows its pages in a
browser window with nothing around it (`--app` in Chrome, Edge, Brave or Chromium) or in the
default browser, as the launcher always did before there was an application.

### Quick Chat, Quick Drop, the appshot and the tray

**Quick Chat** opens over whatever program is in front with a global shortcut — Alt+Space, which is
Option+Space on a Mac — as a small box on the screen the pointer is on: Enter sends, Esc hides it and
keeps the draft. The chip at its top picks where the words go: a new conversation, which is where
they go unless you pick otherwise, the conversation you were last in, or the companion (when the
installation has one); the confirmation line under the box has an **Open** button that shows that
conversation in the window. In the native application a **Computer** button beside it unfolds the
picker of [computer use](#computer-use): choose a window, an app or a display, type the task, and
the agent starts in a new computer chat with control of what you chose, opened in the main window.
`@` attaches a conversation, a project or a file from the last conversation's folder as context; `$` asks for a skill; the microphone uses
the same speech recognition as the composer. A shortcut of its own, Alt+Shift+V, opens Quick Chat
already listening; pressed again it stops, and the words land in the field. The box is the app's own page (`/app/quick`), signed in
by the window's session, so nothing new on the host serves it.

**Quick Drop** is the same window in its other mode, for Atlas: its own shortcut,
Alt+Shift+D (Option+Space is Quick Chat's, and Ctrl+Alt+Space is the Mac's switch between input sources,
so neither could be the default; change it under Settings → Desktop app), opens the box with the caret in a
plain text field. Enter drops what is typed into Atlas and the window closes after a short confirmation —
it does not wait for the Archivist to file the drop, which the host does afterwards; Shift+Enter is a new
line; Esc hides the window and keeps the draft, which is there again at the next press. A picture pasted
into the field, or a file let go of on the window, is attached; the **clipboard** button takes what the
clipboard holds (its text goes into the field, a picture is attached) and the **area** button, which is
the same rectangle as Quick Chat's, attaches a cut of the screen. If the host does not answer the draft
stays and the box says so. The drop is a `POST /api/atlas/drops` marked `source=desk`, sent by the page
with the window's own session, like everything Quick Chat sends. Pressing one mode's shortcut over the
other mode's open window turns the window into it; each box keeps its own draft meanwhile. The hidden
window is made a few seconds after the app first answers, so the first press already finds a drawn page
(it holds one renderer in memory for that).

The **appshot** — a button in Quick Chat, and its own shortcut, Alt+Shift+Space — photographs the
screen under the pointer and attaches the picture; the button beside it offers the other programs'
windows as thumbnails to pick one instead. The **area** button, and its shortcut Alt+Shift+S, freeze
every display under a dimmed overlay: drag a rectangle on any of them and just that part is attached,
at the display's own pixels on a HiDPI screen; Esc or the right button cancels. The overlay shows a
still taken a moment before, so the picture is exactly what was selected. macOS asks once for permission to record the screen
(System Settings → Privacy & Security → Screen Recording); until it is given an appshot says so
instead of attaching an empty picture.

The **tray** icon shows what is running and what waits for you (a dot, amber while agents work, red
while a question or an approval waits; on a Mac the number beside it), and its menu has Open, Quick
Chat, Appshot, the area appshot, dictation into Quick Chat, Quick Drop, Pause or Resume the companion when there is one, and Quit. On Linux the icon needs a
desktop that shows StatusNotifierItem icons: KDE, Ubuntu's GNOME and most others do; plain GNOME
needs the AppIndicator extension, and there closing the window quits unless the background is
switched on (above).

The five shortcuts, and running in the background, are set in the app under **Settings → Desktop app**, which
records a shortcut from the keys you press and says when another program already holds it. They are
kept per computer, in the application's own `desk.json`. On a Wayland desktop a program may grab a
key for the whole desktop only through the desktop's portal, which some desktops refuse; there, bind
a system shortcut to `daedalus --quick-chat`, `--appshot`, `--region`, `--voice` or `--quick-drop` instead — a second
start with one does what the shortcut would.

### Links

`daedalus://open/<session-id>` opens that conversation, from anywhere the desktop can follow a link.
The application is registered for the scheme by its installers and by itself, with no
administrator:

| | How |
|---|---|
| macOS | `CFBundleURLTypes` in the application's `Info.plist`, read by Launch Services when it first sees the app |
| Windows | `HKCU\Software\Classes\daedalus`, written by the application when it starts; the uninstaller removes it when it still points at this installation |
| Linux | `MimeType=x-scheme-handler/daedalus` in the `.deb`'s `/usr/share/applications/daedalus.desktop` |

A link handed to an application that is already running goes to that one; it never starts a second.

### Notifications

The launcher listens to the app's event stream (`/api/events`, as a `launcher` client) and the
application raises a desktop notification for each one the app's router marks for the desktop —
as Daedalus, with its icon, and a click brings the window forward on the conversation it is about.
A launcher on its own uses what the system has instead: `osascript` on macOS, a toast through
PowerShell on Windows, `notify-send` on Linux. The router decides, not the launcher: it
knows whether the app is in front of the operator, their quiet hours and what already reached their
phone. Nothing is bundled for it; a machine without `notify-send` says so once in the launcher's log
and is not asked again.

For a launcher on its own, a click opens what the notification is about where the platform tells
anyone about it: on Windows the toast follows its `daedalus://open/<session>` link, and on Linux the
launcher waits for the click (at most ten minutes, at most eight notifications at once) and shows
the address. On macOS a notification raised by `osascript` carries no link.

After a reconnect the app replays what the launcher missed; anything more than two minutes old is
folded into one line ("3 notifications while the launcher was away"). The stream is authorised with
the token the app minted for itself, which the launcher reads out of the state database and keeps in
memory only. An installation where that token cannot be read gets no notifications and says so;
nothing else changes.

## Public address

A home install behind NAT can hand out agent links and open agent-run services from a phone, while the
app is open. You turn this on in **Settings → Public address**, and nothing else does: the agent may not
raise a tunnel, and a tunnel it starts is refused and reported. Off by default. When the tunnel is down
or the app is closed, the address does not answer.

Only two things are behind it: `/a/`, agent links, and `/s/`, services you shared. The app, its API and
terminals cannot be reached through it, because the router in `tunneld` knows two ports and neither of
them is the app's.

The whole app can have an address of its own through the same provider, from **Remote access to the whole
app** in the same settings: a password and your two-factor code sign a phone in. It is a second address,
never a path of the first, so a page an agent wrote under `/s/` never runs where your session's cookie is.
Behind it is a small front in `tunneld` that knows one port, the host's remote door (`REMOTE_DOOR_PORT`),
which takes nothing but a remote session's cookie, keeps a few settings to this computer, and answers
nothing at all while remote access is off.

| | the app's address | |
|---|---|---|
| **Tailscale** | `https://daedalus.<tailnet>.ts.net:8443` | inside your tailnet only (recommended), or public by Funnel on 8443 |
| **Cloudflare** | a second `*.trycloudflare.com` | a second quick tunnel; new at each start, like the first. Cloudflare decrypts the traffic and sees the cookie |
| **ngrok** | your account's domain | a free account has one, so with agent links on the app's address fails with `plan_one_address`; with them off, the app takes it. ngrok decrypts the traffic |
| **frp** | `https://app.<your domain>` | a second proxy: your DNS and Caddy must answer for `app.<your domain>` too |

Nothing here is hosted by this project. Each option is your own account or your own server:

| | You do | Address | Good to know |
|---|---|---|---|
| **Cloudflare quick tunnel** | nothing; a pinned `cloudflared` is fetched the first time | new at each start | no account. Cloudflare says it is for testing and development, with no uptime promise and up to 200 requests at once. Suits one conversation |
| **Tailscale Funnel** | sign in once with a button, and turn on HTTPS for your tailnet if it asks | stable, `daedalus.<tailnet>.ts.net` | nothing to install, a node inside the app. Beta, with unpublished bandwidth limits. The free plan is for non-commercial use. Traffic is decrypted only on your machine |
| **ngrok** | install ngrok from ngrok.com, accept the path the settings show, paste your token | one stable free domain | 1 GB and 20,000 requests a month on the free plan, and a warning page for browsers in front of HTML, so a shared page shows it once. Agents are not affected. The free tier can show your agent's IP address in headers: see ngrok's terms |
| **Your own VPS with frp** | run `frps` and Caddy on your server, then fill in server, domain, token | yours | no third party reads the traffic. Below |

ngrok is not fetched or bundled: its terms ask for written consent before its client is handed to people
with their own accounts, so you get it from ngrok. The settings show the path they found and run nothing
until you accept it. It then runs only while it is that same file, so an update of ngrok asks again.
`cloudflared` and `frpc` are the pinned copies in the installation's own folder, hashed at every start and
replaced if they differ; a copy on your `PATH` is not used, because `PATH` holds folders the agent can write.

Tokens stay in the local state folder, in `0600` files. They are never logged and no answer of the API
carries one. Whether the agent can read them depends on the machine: the policy refuses a command that names
the file, which is a match on words, so what really stands in the way is the sandbox. On Linux with
`tools.exec.sandbox = workspace` (the default), the folder, `launcher.json`, the provider keys' folder, the
state folder, `.env` with the Telegram token, and the backups that copy them are not in a command's
filesystem at all, nor in a sandboxed terminal's once its terminal daemon is current. On a Mac, on Windows,
or with the sandbox off, a command that builds the path can read them, `keyproxy.env` and `.env` included,
and the settings say so beside the token field and on the key proxy's card. A team member in a terminal
(Claude Code, Codex) runs outside the sandbox everywhere.

None of the clients opens a local control port. ngrok runs with `web_addr: false` and `--inspect=false`, and
`frpc` with no admin server: open, either would take orders from any program on this machine. Their state
comes from their logs. `cloudflared`'s metrics port takes no orders, and it is sealed from the agent too.

### Your own VPS

Point a domain at the server, open ports 80, 443 and 7000, choose a long token, and run `frps` and Caddy:

```toml
# frps.toml
bindPort = 7000
vhostHTTPPort = 8080
auth.token = "<your token>"
```

```
# Caddyfile; the second name only if the whole app has an address too
agent.example.com, app.agent.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

In Settings: server `agent.example.com:7000`, domain `agent.example.com`, the same token. The app fetches a
pinned `frpc` (0.72.0). On Windows, Defender may flag it as a hack tool: that is about frp, and it stops only
this option.

The link from `frpc` to your server is TLS, but `frpc` does not verify the server's certificate unless it
has a CA of yours (`transport.tls.trustedCaFile`), which this form does not set. The token is not sent in the
clear, but someone on the path could stand in for your server and read the traffic.

### One address, two doors

The two things behind an address have different risks and usually share a hostname, because a tunnel maps
one. `/s/` pages are written by agents and run as scripts on that origin. The door has nothing a browser
holds: no cookies, tokens only in agents' hands, invites only in links, and answers that are never HTML and
carry a sandbox. The router adds what is left: a request to `/a/` made by a web page is refused by its fetch
metadata, cookies are dropped on the way to it, and a request's path is refused if it could be read as
another further on. All shared services share that origin with one another, as they do at the services door:
a page of a public service can use a visitor's phone pass or key cookie for another service, with `fetch` or a
WebSocket, because a cookie's path is no wall inside one origin. So do not make public a service you do not
trust on an address your phone uses.

### From a phone

A service's share sheet has **Open on a phone**. On the same Wi-Fi the QR is for this machine's home address,
and a door opens there for an hour. Your firewall may ask about it the first time. Otherwise the QR goes through the public address.
Either way a private service stays private: the code works once within ten minutes and opens that service
in that phone's browser for twelve hours, by that door only, so a pass read off the Wi-Fi (it is plain http
there) does not work through the public address. A service with a key gets a code as well, never its key.
**Forget phones** ends all of it, and so does changing how the service is shared or replacing its key.
Sharing a service with everyone is the same switch it always was.

### After a sleep

`tunneld` looks at its client every five seconds, and notices a sleep as a gap in the wall clock and a new
network as a change of this machine's addresses. It says `reconnecting` when the client has lost its
connection, and it calls an address answering only when a request sent out through it has come back.
A client that has not recovered in 45 seconds is started again, which on a quick tunnel means a new address,
so it gets that chance first. Measured on `cloudflared` 2026.10.7, freezing it and `tunneld` to stand in for
a sleep: the address came back by itself, unchanged, 7 s after 130 s and 10 s after 7 min. After 30 min the
edge had dropped the tunnel: it stayed down, `tunneld` said `reconnecting`, started the client again after
50 s and was answering on a new address a minute after the thaw, so links handed out before that are dead. A
frozen process is not a real laptop lid, and the other clients have not been measured.

### What the door gives up here

On a server the door runs with no network at all, as its own user, in a container. Natively it runs as you.
What the launcher can put back depends on the system, and the Health screen says which you got:

- **Linux with bubblewrap:** no network at all, a root holding only its own folders. Nearly the same. The front,
  which reads strangers' bytes first, gets the same root with the loopback network left in.
- **macOS:** a seatbelt that starts from denying everything, used only after a probe inside it passes. If that
  fails, one that takes away only IP and your home folder, which is hygiene and not a wall: a door taken over
  there can still start programs and write outside your home. Neither has been run on a real Mac yet. The front
  stands outside either.
- **Windows, or a folder too deep for sockets:** nothing is a wall. The door's own process refuses to start
  programs or dial out, which stops a mistake and not code running inside it. In this form the door also names
  its own ports in files the front and the host read, so a taken door could send them to another port; the door
  already holds the token, so that gives it nothing new.

What holds everywhere is that its environment is built from nothing, and it has no keys, no tools and no
code that reaches for anything. `all` stays unavailable to a guest where no sandbox exists.

## Commands

| Command | What it does |
|---|---|
| `daedalus-desktop` | open the application beside it; a launcher on its own sets up if needed, starts the stack and opens the app |
| `daedalus-desktop setup` | ask the questions again and rewrite the configuration |
| `daedalus-desktop status` | what is configured, what is running |
| `daedalus-desktop stop` | stop the containers; they stay down until started again |
| `daedalus-desktop logs -f` | the stack's logs |
| `daedalus-desktop update` | move the checkout to what is published and restart, after a checked backup of the data; a failed start puts the data back. Native mode only for now; see [UPDATES.md](UPDATES.md) |
| `daedalus-desktop check-update` | say whether a newer launcher release is published; installs nothing |
| `daedalus-desktop upgrade [--yes]` | move to a newer launcher release: asks, stops the stack, backs up and verifies the data, swaps the launcher, updates and starts, and rolls both back on failure. Native mode only for now; see [UPDATES.md](UPDATES.md) |
| `daedalus-desktop open` | open the app (in the browser, for a launcher on its own) |
| `daedalus-desktop pair` | print a fresh pairing link for signing in to the app |
| `daedalus-desktop uninstall [--keep-data \| --remove-data]` | remove the containers, networks and volumes (Docker mode) or the runtime and local state (native); `--remove-data` deletes the data folder too. The uninstallers run it; see [Uninstalling](#uninstalling) |
| `daedalus-desktop import DIR` | move an older installation's data folder into the per-user one; with Daedalus closed |

The launcher is in the application's folder: `%LOCALAPPDATA%\Programs\Daedalus\daedalus-desktop.exe`
on Windows, `/Applications/Daedalus.app/Contents/MacOS/daedalus-desktop` on macOS,
`/opt/Daedalus/daedalus-desktop` from the `.deb`.

Flags: `--data DIR` (default: [the per-user folder](#the-folder)), `--port N` for the launcher's own
page (default 8770, any free one when that is taken), `--setup` to ask the questions again on a
start, `--version`.

On the setup page, **a field left empty keeps whatever is already in force** — re-running setup to
change the model does not blank the provider keys, and the public address set by hand in
`data/.env` is never touched. A key is removed by deleting its line from
`data/daedalus-secrets/keyproxy.env`.

## Signing in

The first start opens the app through a one-time link the stack writes when it comes up, and the
launcher offers that link once, while it belongs to that start. Afterwards `open` goes to the app
itself, whose login screen takes Telegram or a pairing link. `daedalus-desktop pair` prints a fresh
link whenever a browser needs one — a new machine, a cleared cookie jar, or a session that has
expired. Each link opens once and expires after thirty minutes.

With two-factor sign-in on (Settings → Security, in a browser), a browser is asked for the code from
the authenticator app after the link. The desktop window is not: when its session ends it asks the
launcher for a link of its own (`auth pair --window`), which lives two minutes, is never written to a
file, and signs the window straight in. Minting one takes running a command inside the installation,
which is more than the code would guard. The window does not offer to set two-factor up, for the same
reason.

Settings that are not on the setup page — a GitHub token for self-development, a public address for
the app, extra providers and the search APIs — are edited in `data/.env` and
`data/daedalus-secrets/keyproxy.env` afterwards, exactly as on a server. `deploy/env.example` and
`deploy/keyproxy.env.example` in the checkout describe every key.

## Self-development on a desktop install

A desktop install has the checkout and usually no GitHub token, so the capability probe resolves
`[self_change] mode` to **`local`**: the agent gets `SelfWorkspace` and `SelfApply` and improves its own
code in the checkout the stack runs from, with no fork, no remote and no pull request. The app marks the
Changes screen `local`.

**How a change reaches you.** The agent works in a worktree, runs the tests through `Verify`, commits, and
calls `SelfApply`. Its commits are fast-forwarded onto the checkout's own branch — a plain local git
history you can read with `git -C data/daedalus log` — and then three places say the same thing:

- the app shows a strip above the screen, *"Changes are ready — restart to apply"*, with the summary and a
  **Restart** button;
- the launcher's status page shows a card with the same line and a **Restart to apply** button;
- `daedalus-desktop status` prints a `changes` line.

Any of the three applies it, and so does the plain thing: **close the app and open it again.** The
checkout is what runs — the image only supplies the environment — so the containers coming back up is the
whole of applying a change.

**What protects you.** The restart is not a leap. The supervisor checks out the agent's commit into a
detached worktree of its own and runs there: `uv sync` (only when `uv.lock` or `pyproject.toml` changed —
the virtualenv lives on the `daedalus-venv` volume and survives), `compileall`, `daedalus-server check` and the
smoke tests. Only if all of that passes is the running bot stopped. A change that fails is taken back out
of the checkout and the app says so with the reason. A change that passes but cannot stay up — three
starts dying within ten minutes — puts the last known-good commit back on its own and tells you; the
commit is not lost, it is still on the branch the agent made it on. A change to the `Dockerfile` or the
system packages is applied as far as a restart can take it, and says the rest needs
`daedalus-desktop update`.

Give the install a `GITHUB_TOKEN` with Contents and Pull requests on both forks and it
resolves to `server` instead — the full worktree → pull request → approval → rebuild workflow.
Set `mode = "off"` in the configuration and the subsystem is not there at all: no tools, no screen, no
`/api/proposals`, and nothing in the prompt about changing its own code. `daedalus-server doctor` names the
mode it resolved and what a mode you chose yourself is missing.

## Native mode

The same agent, the same supervisor, the same code — with the operating system where the container
was. What that changes, in both directions.

### What is downloaded, and where

Everything goes into the runtime folder and nowhere else. No package manager is run, no PATH is
changed, nothing is installed system-wide — uv is told not to put a `python3.12` into `~/.local/bin`
and not to register the interpreter in the Windows registry, both of which a plain
`uv python install` does. Every version is pinned in `desktop/runtime.go` next to the SHA-256 the
publisher published, and **a download whose hash does not match is not used**: it is refused by name
and the start fails saying so.

With the application, nothing in the table below is downloaded on a first run: it comes with the
application, in [the seed](#the-seed). The table is what a launcher without a seed fetches, and what
the seed was made of.

| | Version | Download | On disk | Where it comes from |
|---|---|---|---|---|
| `uv` | 0.12.15 | 19.4 MB (Linux x86-64) | 50 MB | astral-sh/uv release, `sha256.sum` |
| CPython | 3.12.14 | ~32 MB | 103 MB | python-build-standalone, fetched **by uv**, which checks its own downloads; the build is pinned in `runtime.go` too, for checking the seed's copy before uv is pointed at it |
| `rg` | 15.2.0 | 2.3 MB | 5 MB | BurntSushi/ripgrep release, its own `.sha256` |
| `git` | — | — | — | the machine's own, everywhere but Windows |
| MinGit | 2.55.0.5 | 39 MB | ~120 MB | git-for-windows release; **Windows only** |
| the environment | from `uv.lock` | the rest of the 103 MB | 85 MB | PyPI, through uv, against the lock |

**Measured, Linux x86-64, from an empty folder to the app answering: 103 MB over the wire, 26
seconds.** On disk that is 245 MB of runtime (73 MB of it uv's wheel cache, deletable at any
time) and 390 MB for the whole installation including the checkout. A warm start — everything
already downloaded — is **4.3 seconds** from launching the binary to `/app/` answering 200. macOS is
smaller (CPython is about half the size there) and Windows larger by MinGit.

### The seed

Every package — the Windows installer, the `.dmg`, the `.deb`, the AppImage and the archives `upgrade`
installs from — carries a `seed` folder beside the launcher (`Contents/Resources/seed` in the Mac
application) with what a first run would otherwise download:

| | Windows x86-64 | What it is |
|---|---|---|
| `code/` | 13.7 MB | the checkout at the release's commit: `git archive` of the release's own commit — the tree codeload serves, `export-ignore` and all |
| `<system>/runtime/` | 58 MB | uv, ripgrep and (Windows) MinGit, the publishers' own archives |
| `<system>/python/` | 22 MB | the interpreter uv installs, laid out as a uv mirror |
| `<system>/wheels.tar.gz` | 26 MB | uv's cache holding every package of the release's `uv.lock`, for every variant of the system (C library, macOS version) |

The release workflow makes it once, with `daedalus-desktop make-seed`, through the same pinned table
the launcher downloads with, and refuses a release whose seed cannot build the environment offline on
the runner; each system's package job then runs a first run from its own package and fails if
anything was downloaded. It is inside the files `SHA256SUMS` lists and the release key signs, so it is
no new way in; even so, the launcher checks everything it takes from it — the runtime archives and the
interpreter against the pinned hashes, the code and the package cache against the seed's manifest —
and downloads whatever is missing or does not match instead. The interpreter is installed by uv from
the seed as a mirror, and uv checks it against its own hash as well. The environment is built offline
from the package cache; a package the cache does not have (cbor2 and cryptography publish no wheel for an
Intel Mac, so one builds them, as it always did) sends the build online, from the same cache.

The checkout a seed makes is the release's commit, not `main`: **Update** moves it to `main`
whenever it is pressed, exactly as before, and a new release's package cache is laid over the old one
on the start after the upgrade. A release installed over an older installation brings an older
checkout to its own commit from the seed, offline, on its first start; a checkout already past it is
left where it is. A fork named by `DAEDALUS_GIT_REMOTE` is never given the release's code.

Measured on a Windows 11 desktop (i9-10900F), from an empty folder to the app answering, with the
same harness both ways (`--shell`, as the application starts it):

| | runtime | checkouts | environment | start | total |
|---|---|---|---|---|---|
| downloading, evening line (GitHub at ~330 KB/s) | 14 s | 43 s | 61 s | 8 s | **126 s** |
| downloading, the same line at night | 14 s | 11 s | 5 s | 7 s | **37 s** |
| from the seed, twice | 3–5 s | 7–9 s | 4–5 s | 8 s | **24 s** |

Most of the checkouts' seven seconds is git committing the tree; the start is the app's own boot. The
figure with the seed does not move with the line, because nothing is fetched. Every package is larger
by the seed: the Windows installer is 232 MB (113 MB without), the `.deb` 214 MB (108 MB), the `.dmg`
402 MB (261 MB).

Optional, fetched only when something asks for them — `daedalus-desktop install node` /
`daedalus-desktop install browser`, or the buttons on the launcher's page:

| | Download | What needs it |
|---|---|---|
| Node 24.21.0 | 58 MB (Linux x86-64) | four skills that shell out to `npx`, and rebuilding the Mini App |
| Chromium, full and headless shell | 316 MB (Linux x86-64: 193 MB full, 120 MB shell); 656 MB on disk | the agent's browser (the full build, under `browserd`), the browser skills and `ImageView`'s screenshots (the shell) |

Against Docker mode that is roughly four times lighter to download, and it does not need Docker
Desktop — a ~600 MB application with a multi-gigabyte VM disk behind it — at all.

### The isolation, honestly

Everything in the agent still applies, because it was never the container doing it: the policy
engine with its ASK and DENY rules, the approval gates, the protected paths, the egress allowlist,
the per-run and per-day spending caps the supervisor enforces from its own environment, and the
public-text gate. `daedalus-server doctor` prints the same sentence.

What is gone is the wall behind them:

- **`Exec` runs as you.** A command the agent runs has your files and your credentials, and the only
  things between it and them are the rules above. On Linux bubblewrap still confines what a command
  **writes**: `tools.exec.sandbox` **defaults to `workspace`** on a native install where bubblewrap
  actually runs — there is no container here to be the wall instead. It binds the filesystem
  read-only rather than hiding it, so it is a wall against writing and not against reading; what
  refuses the installation's own files is the rule below. Ubuntu 24.04 and Debian 13 forbid
  unprivileged user namespaces out of the box, and `bwrap` is often installed on them anyway by
  flatpak or a desktop; there the probe fails, the default is `off`, and the doctor says which of
  the two it is. On macOS and Windows there is no bubblewrap, and the doctor says so rather than
  reporting it as missing software.
- **Key isolation is weaker, but not gone.** The key proxy is still a separate process, still the
  only one that holds a provider key, still bound to `127.0.0.1` and nothing else, and the key file
  is still `0600` outside every folder the agent works in — the agent process never holds a key. But
  a shell the agent starts runs as the same user, and a file mode protects nothing from a process
  that owns the file. So the rule below names it instead.
- **The ports are the machine's.** A service a session starts is given `$HOST=127.0.0.1` and told to
  bind it, and nothing is published to the network; a server that ignores `$HOST`, as many do by
  default, or a command that names `0.0.0.0` itself, listens on your LAN as well, and nothing here
  stops it. Even on loopback it is the interface every other program of yours can reach.
  `SERVICES_PUBLIC_HOST` is `localhost` and not the `127.0.0.1` the app opens on, because cookies
  ignore ports: on the same name, opening a service would send it your session cookie. The
  supervisor's own command channel is a socket file with an owner everywhere but Windows, where it
  has to be a loopback port: there it asks for a secret it keeps in `data/state/supervisor.token`,
  because a port has no owner and a file does.

**Two rules exist only here**, and both are off in Docker mode, where the directories they name are
not in the container at all:

| | |
|---|---|
| **The installation's own files are refused, to read as well as to write** | `data/daedalus-secrets/` (the provider keys), `data/state/daedalus.sqlite` and its journals, `data/state/supervisor.token`, the launcher's executable and the whole of the runtime and the local state folders. Through `Exec` too — `cat`, `cp`, a redirection, a `tar -C` — because the rule reads the paths in the command, not only the tool that was called. A denial is final: no approval lifts it. |
| **A path in your home folder, outside every project, asks** | Anything under `$HOME` that is not a project root, a session workspace, the checkout or part of the installation is a question with an approval key. *Allow once* in the app, or `/allow <key>` in the chat, lets that exact call through one time. |

Everything else is where it was: the egress allowlist still escalates a host it does not know, the
spend caps are still the supervisor's and not the agent's to edit, and `GOVERNANCE.md` is still the
one file the agent can read and cannot change. `daedalus-server doctor` prints the isolation in one line,
and so does the launcher's status page.

If any of that matters more than 500 MB and a second of start-up, use Docker mode. That is the
whole of the trade, and the setup page says it in those terms.

### The supervisor, and the launcher above it

`launcher/supervisor.py` is unchanged and does the same job in both modes: it starts the bot,
restarts it when it dies, preflights a change on a detached copy of itself before letting it run,
and rolls a revision back that cannot boot three times in ten minutes. In Docker mode it is PID 1 of
the container; here it is a child of the launcher, and the launcher does what compose did — rotates
its log, starts it again when it exits, and stops it on quit.

**Apply is therefore two hops, not one.** The launcher asks the supervisor for a restart over its
socket; the supervisor preflights the commit and re-execs the bot only if that passes. Stopping and
starting the process from the launcher would put the change live with nothing having looked at it,
which is why Apply does not do that.

Three small differences inside the supervisor, all of them about the platform rather than the mode:
the command socket is a file in the state directory where there are unix sockets and a loopback port
on Windows where there are not; the zombie reaper reads `/proc` and is therefore Linux-only; and the
owner-restoring `chown` exists because a container runs as root over a host mount, which is not the
case when it is your own process writing your own files.

### Host terminals

A native install's terminals are **host terminals**: shells on this machine, as you, in your home,
with your own logins and PATH (the runtime's tools come after yours). They are served by `ptyd`, the
terminal daemon, which each release archive carries beside the launcher (`ptyd`, `ptyd.exe`, or
`Contents/MacOS/ptyd` in the Mac bundle). The launcher starts it first, as a child of its own beside
the supervisor rather than under it, so **applying a change or restarting the agent leaves every
terminal running** and the app reattaches. **Quitting the launcher ends them**, as it ends the agent:
nothing of the installation keeps running behind a closed launcher. A daemon that crashes is started
again with the supervisor's backoff; the terminals it held are gone, and the app shows them lost.

- On Linux and macOS the daemon listens on a socket in the local state's `ptyd/run/` (loopback TCP when
  the folder is so deep that the socket's path would be too long); on Windows on a loopback port,
  with the directory's access list giving it to you alone. The directory is sealed from the agent.
- **Updating it** is updating the launcher: a new release carries its daemon, and the restart that
  installs it ends the terminals like any quit.
- A build without the daemon (`go build` in `desktop/`, most often) still runs; the app shows host
  terminals unavailable with "this build carries no ptyd". `DAEDALUS_PTYD=/path/to/ptyd` names one
  built by hand (`ptyd/release.sh`, or `go build ./cmd/ptyd` for a daemon without the screen emulator).
- On Windows the shell is PowerShell 7 when it is installed, else Windows PowerShell; there is no
  sandbox toggle there, and no process statistics.
- Docker mode on a desktop has container terminals only (the `terminals` service); the launcher starts
  nothing for them.

### The agent's browser

The agent's browser natively is `browserd`, the browser daemon, which each release archive carries
beside `ptyd` (`browserd`, `browserd.exe`, or `Contents/MacOS/browserd` in the Mac bundle). The
launcher starts it after the terminal daemon, as another child of its own, so applying a change or
restarting the agent leaves every browser open; **quitting the launcher closes them**. Chromium is
not in the archive: `daedalus-desktop install browser` fetches Playwright's pinned builds into
the runtime's `browsers/` — the full Chromium the daemon runs, and the headless shell the browser
skills drive (Playwright's headless launch looks for that one and does not start without it).

- **The wall.** There is no container here. Every connection a page makes goes through the daemon's
  own proxy, which refuses your LAN, cloud metadata addresses and the installation's own ports (the
  app's API, the key proxy, the daemons' hook ports, the launcher's page), on loopback and on your
  machine's other addresses alike. Your other local ports are a question you answer once; the
  services the agent starts are open. **That proxy is the only wall** between a page and your
  machine: `daedalus-server doctor` says so under "browser walls (host)".
- **The sandbox.** Chromium's own sandbox is always on. On Ubuntu 23.10 and later a downloaded
  Chromium cannot make the user namespaces it sandboxes with, so the launcher hands it the setuid
  helper of a Chrome or Chromium installed on the system (`/opt/google/chrome/chrome-sandbox` and
  the like) when there is one. With none, the browser does not start, and the doctor names the fix;
  the daemon never turns the sandbox off by itself.
- **Memory.** On Linux the daemon and every Chromium it starts run in a systemd scope of yours
  capped at 3 GB (`systemd-run --user --scope -p MemoryMax=3G`), when your session has a user
  manager to ask; without one they run uncapped and the launcher's log says so.
- **Profiles**, which hold the logins you make for the agent, live in the local state's
  `browserd/state/`, and the run directory in `browserd/run/` beside it; the agent's policy seals
  the local state folder whole. `DAEDALUS_BROWSERD=/path/to/browserd` names a daemon built by hand
  (`browserd/release.sh`); a build without one shows the browser unavailable with "this build
  carries no browserd".
- Docker mode on a desktop runs the `browser` compose service instead when `COMPOSE_PROFILES=browser`
  is in the data folder's `.env`, from the published `:browser` image.
- **Not yet proven:** the Mac's Gatekeeper on a Chromium downloaded into the data folder, and the
  whole of it on Windows, where it is cross-compiled but has not run.

### Your own Chrome

Besides the agent's browser, the agent can work in **your** Google Chrome, with your logins, through
the Daedalus extension. Chrome only, whatever its version. The launcher's part:

- **A second daemon.** `browserd serve --env user --backend attach` starts beside the first, with its
  own run directory (`browserd-user/run`, handed to the agent as `BROWSER_USER_DIR`) and token. It
  launches no Chromium; it waits for the extension.
- **The extension folder.** Each release carries the extension unpacked: the release of
  [anchor-inference/daedalus-chrome-extension](https://github.com/anchor-inference/daedalus-chrome-extension)
  that `desktop/extension.lock` pins, its zip checked against the pinned sha256 when the release is
  built. On every start the launcher checks it file by file against its `SHA256SUMS` and its key against the pinned id, and copies it
  into the local state's `browser-extension/`. That folder keeps its path across releases, which is
  what Chrome remembers an unpacked extension by. You load it once: `chrome://extensions`, Developer
  mode, *Load unpacked*.
- **The connector**, written only when you press *Register* in Settings → Environments → Your Chrome: a
  native-messaging host named `com.daedalus.browser`, allowed to the Daedalus extension alone, that
  starts `browserd bridge` through a small wrapper in `browser-connector/`. On Windows the manifest
  is named by `HKCU\Software\Google\Chrome\NativeMessagingHosts\com.daedalus.browser`; on macOS
  and Linux it is written into each installed channel's `NativeMessagingHosts` folder
  (`~/Library/Application Support/Google/Chrome/…`, `~/.config/google-chrome/…`). Chrome reads these
  when it starts, so a Chrome already open needs a restart. Removing it, or uninstalling, deletes
  ours and nothing beside it; a start after an upgrade rewrites a registration that names the old
  browserd, and never creates one.
- **Detection.** Stable, Beta, Dev and Canary, with their profiles from `Local State`, whether each
  is running, and the policies that stand in the way (developer mode off, extensions or native hosts
  blocked, developer tools disallowed): reported, never enforced — Chrome does that, and
  `chrome://policy` shows the whole. A Flatpak Chrome is listed as unsupported: its sandbox cannot
  start the bridge. `daedalus-desktop status` prints the same as `chrome`, `connector`, `extension`
  and `policies` lines.

The app reaches all of it over the launcher's loopback page with the token from the handover file:
`GET /api/browser/user` (the report), `POST /api/browser/user/register` and
`POST /api/browser/user/unregister` (each answers the new report).

### Computer use

Computer use is the agent seeing and driving your own screen, in the native application only.
`deskd`, the desktop daemon, does the capturing and the input. Each release archive carries it beside
`browserd` (`deskd`, `deskd.exe`, or `Contents/MacOS/deskd` in the Mac bundle), and the launcher
starts it after the browser daemon as another child of its own. It starts directly, never through
launchd or a systemd scope, because macOS gives its privacy grants to the program that started it,
which is Daedalus. It touches nothing until you grant a lease: one window, one app, one display or
the whole desktop, for a time you choose. Moving the mouse or pressing a key pauses the agent. A
locked screen stops it, and so does **Stop**. Quitting the launcher ends any lease and releases
whatever the agent held down.

- **Files.** These live in the local state's `deskd/`. `run/` holds the endpoint and the token the
  agent's host connects with (the host is told this folder as `COMPUTER_HOST_DIR`). `state/` holds
  `operator.token` and `audit.jsonl`. `config.json` is written by the launcher before every start.
  The operator's token grants leases, so only the launcher reads it. The agent is never told where it
  is, and its policy seals the local state folder whole. The audit records metadata only: which
  action, where, how many characters were typed (never which), and never a picture. The daemon's log
  is `deskd.log` in the launcher's logs, and what it printed before that log was open is in
  `deskd-output.log`.
- **What the agent can never touch.** `config.json` names Daedalus itself on the daemon's protected
  list, so the agent cannot press "allow" on its own approval card or type into its own composer:
  - on macOS, the bundle id `io.github.anchor-inference.daedalus` and the executable `Daedalus`;
  - on Windows, the executable `Daedalus` (the `.exe` is ignored);
  - on Linux, the executable `daedalus` and the window class `daedalus` (Electron's; compared
    without case, so it also covers `Daedalus`);
  - everywhere, the launcher's own executable `daedalus-desktop`, the launcher's pid, and the
    application's pid when the launcher runs under it.

  **What it does not cover:** the app opened in an ordinary browser tab. The daemon tells apps apart
  by process, and that tab belongs to your browser, which a lease can reach. Use the application's
  own window while the agent has the screen.
- **The launcher's API.** The host reaches the daemon only through the launcher, on the launcher's
  loopback port. Every route needs the launcher's token (`X-Daedalus-Desktop`, from `launcher.json`),
  reads included, since window titles are yours. Every route answers in native mode only (501
  otherwise). A launcher with no daemon running answers 503 with `{available: false, reason}`. A
  refusal from the daemon comes back as 409 with its `{code, message, data}` unchanged.

  | Route | Body | Answer |
  |---|---|---|
  | `GET /api/computer` | — | `available`, `platform`, `permissions`, `secure`, `lease`, `human`, `displays`, `limits`, `version` |
  | `GET /api/computer/apps` | — | the apps and windows on screen, protected ones marked, to choose a scope from |
  | `GET /api/computer/preview?display=…\|window=…&max=…` | — | a JPEG thumbnail (`image/jpeg`, never cached) of a display or a window, 480 pixels on the long edge by default and 960 at most; no lease needed, Daedalus's own windows refused |
  | `POST /api/computer/grant` | `{session, scope: {kind: window\|app\|display\|desktop, window?, app?, display?}, ttl_ms}` | `{lease}` |
  | `POST /api/computer/revoke` | `{session?}` | `{revoked}` |
  | `POST /api/computer/stop` | `{}` | `{stopped: true}` |
  | `POST /api/computer/resume` | `{}` | `{resumed}` (after the pause your own input caused) |
  | `POST /api/computer/permissions` | `{which: screen\|accessibility\|input_monitoring}` | `{which, state, permissions, hint}` |

  The protocol behind it is in [`docs/architecture/computer.md`](../docs/architecture/computer.md).
- **While the agent has the screen** the application shows it on the desktop itself, not only in
  the app: a thin red border, three points on every side, around exactly what you granted (amber
  while your own input has paused the agent) — just outside the window, around each window of the
  app, along the edge of the display, or along every display for the whole desktop — following the
  window as it moves; a small dark note at the top of that display saying how to stop; and **Stop
  the agent** at the top of the tray's menu. **Ctrl+Alt+Esc** (⌃⌥Esc on a Mac; Ctrl+Alt+Shift+Esc where that is taken, as KDE takes
  it for xkill) stops the agent from anywhere. The chord is registered only while a lease lasts, so
  it takes nothing from other programs the rest of the time. These windows ignore the mouse, never
  take the focus and ask to be left out of screen captures (honoured on Windows 10 2004 and later and
  on macOS), so the agent's screenshots do not show them. On Linux there is no note, only the border:
  the X11 daemon finds the window under a point by the stacking order, where an always-on-top note
  would turn a click aimed beneath it into a refusal. The launcher tells the application about the
  lease and the rectangles it covers over their stdio link (`{"event":"computer"}`, checked once
  a second, twice while a lease lasts) and carries the Stop
  the same way (`{"command":"computer-stop"}`), so the application never holds the launcher's token.
- **macOS permissions.** The daemon needs **Screen Recording** to see and **Accessibility** to act,
  both in System Settings → Privacy & Security. The application is signed ad hoc, and macOS ties
  these grants to the exact build. **Every update loses them**, even though System Settings may
  still show Daedalus switched on. After an update, remove Daedalus from both lists and add it again.
- **Linux** works on X11 sessions. On a Wayland session the launcher starts no daemon, and the app
  says computer use is unavailable there. `DAEDALUS_DESKD=/path/to/deskd` names a daemon built by
  hand. A build without one shows computer use unavailable with "this build carries no deskd".
- **The accessibility tool.** For the tree tools (reading a window's elements and acting on them by
  reference) the daemon runs [agent-desktop](https://github.com/vercel-labs/agent-desktop), a
  program of vercel-labs' under the Apache License 2.0. Daedalus does not build it: each package
  carries the release `desktop/agent-desktop.lock` pins, unmodified, beside `deskd` —
  `agent-desktop` with `agent-desktop-linux-clipboard-owner` on Linux, `agent-desktop.exe` on
  Windows, `Contents/MacOS/agent-desktop` with `agent-desktop-macos-helper` in the Mac bundle (both
  architectures joined into one file, as for the daemons). The launcher hands its path to the
  daemon (`--ax-bin`), or `--ax-bin off` when the package has none;
  `DAEDALUS_AGENT_DESKTOP=/path/to/agent-desktop` names another, and `DAEDALUS_AGENT_DESKTOP=off`
  leaves the tree out. Without it, or where it cannot run (Linux with a glibc older than 2.35),
  computer use works as before with screenshots alone. No digest is passed with the path: the bytes
  are checked by `SHA256SUMS` and the release signature before an install or an upgrade, and on macOS
  by the bundle's signature, which rewrites the file after the release's digests are known.
  - **How it gets into a release.** The workflow's `agent-desktop` job runs
    `desktop/stage-agent-desktop.sh`, which downloads the five archives and refuses any whose
    sha256 is not the lock's, whose build provenance (`gh attestation verify`, Sigstore) is not that
    project's release workflow on a GitHub-hosted runner at the commit the lock pins, or which holds
    anything but the expected files. Any refusal fails the build, so there is no package without
    it. The binary is never run on the build machines. It is not code-signed by us on Windows, where
    nothing of ours is; on macOS it is signed with the bundle, ad hoc or with the Developer ID,
    exactly as `deskd` is; `SHA256SUMS` and the release signature cover the packages that carry it.
  - **Its licence** is in `THIRD_PARTY_NOTICES.txt`: at the top of the installed folder on Windows and
    Linux, in `Contents/Resources` on macOS. The text comes from
    `desktop/third-party/agent-desktop.LICENSE`, a copy of the project's `LICENSE` at the pinned commit.
  - **Moving to another release.** Change `version=` and `commit=` in `desktop/agent-desktop.lock`
    and replace the five digests. The release's tag names the commit and GitHub lists each archive's
    digest:

    ```sh
    v=1.0.3
    gh api repos/vercel-labs/agent-desktop/git/ref/tags/v$v --jq .object   # type "commit": its sha is the commit
    gh api repos/vercel-labs/agent-desktop/releases/tags/v$v --jq '.assets[] | select(.name | test("^agent-desktop-v")) | "\(.digest) \(.name)"'
    ```

    Then check that the licence did not change
    (`gh api "repos/vercel-labs/agent-desktop/contents/LICENSE?ref=<commit>" --jq .content | base64 -d | diff - desktop/third-party/agent-desktop.LICENSE`),
    and stage it once (`desktop/stage-agent-desktop.sh <empty folder>`): it proves the digests and the
    provenance before CI does. Read the release's changelog for anything the daemon relies on — the
    daemon accepts agent-desktop 1.x from 1.0.2 on and refuses another major version.
- **Not yet proven:** the Windows and macOS daemons on real machines. The Windows build is compiled
  and vetted only, and the macOS build is compiled on the release runner and has not driven a real
  screen.

### Windows

Implemented and cross-compiled, with the path and argument logic under tests of its own, but **not
run on a real Windows machine** — see [what is not yet proven](#what-is-not-yet-proven).
MinGit is unpacked into the runtime's `git/` with no installer and no PATH change. It ships `sh.exe`
(a dash), **not** bash: `Exec` runs `sh -c` there, so a command written with bash arrays or `[[ ]]`
will not run. The supervisor listens on a loopback port (`127.0.0.1:8769`, or a free one near it —
[the ports choose themselves](#the-ports-choose-themselves)) instead of a socket file — which is a port
any process on the machine can reach, where the socket file has an owner; it is the platform's
limitation, not a choice, and it is stated here rather than hidden.

### What is not yet proven

- Everything Windows: the MinGit unpack, `sh -c`, the loopback supervisor, `taskkill` stopping the
  tree. Compiled, unit-tested for the path and argument logic, never run on Windows.
- The terminal daemon on Windows: the pseudoconsole, the job object, the access list, PowerShell
  and its shell marks, the hard-linked hook command. Cross-compiled with the emulator for amd64 and
  arm64, its text rules unit-tested everywhere; its tests of a real console run only on the release
  workflow's Windows runner. Older console hosts may drop the shell's marks.
- macOS: the `xcode-select` probe and the folder dialog. Compiled, unit-tested, never run on a Mac.
  The terminal daemon has only been vetted for macOS; its tests and the signing of the nested binary
  run for the first time on the workflow's Mac runner.
- The folder picker's dialogs (`osascript`, `FolderBrowserDialog`, `zenity`/`kdialog`) — each needs
  its own desktop.

## Disk

In **native mode** there are no images at all: the runtime is 245 MB after a first start (73 MB
of it uv's wheel cache, safe to delete at any time) and the whole installation is about 390 MB with
the checkout in it. `install node` adds 58 MB of download, `install browser` 316 MB (656 MB on disk).

In **Docker mode**, one image, and the key proxy is a second container from it:

| Image | Size on disk | Why |
|---|---|---|
| `ghcr.io/ascorblack/daedalus` | 478 MB unpacked (114 MB to pull) | Ubuntu, Python, uv, the environment, the built Mini App. Runs the agent and the key proxy |
| `aiogram/telegram-bot-api` | ~66 MB | the local Bot API server; only with Telegram on |

Budget **about half a gigabyte for the image**, plus the volumes: the database and the agent's
memory are megabytes, but the per-session workspaces grow with what the agent downloads and builds.
`uninstall` without `--keep-data` removes the volumes; images are removed with `docker image prune -a`.
The agent core in this image is the compiled wheel the lock pins, installed with the rest of the
environment; `daedalus-server doctor` reports which token counter is active under "token counter".

What is not in it, and what it costs to add:

| | Size | How |
|---|---|---|
| the browser skills (Playwright, a headless Chromium, Pillow) | +~550 MB | run the `:browser` tag of the same image; it shares every layer below the last |
| a self-hosted SearXNG | +~382 MB | `--profile search`. Without it `WebSearch` goes to DuckDuckGo directly |
| the rebuilder, for a server that builds its own images | +~237 MB | `--profile selfdev` |

The image is published for `linux/amd64` and `linux/arm64`, so Apple Silicon pulls it like
everything else. If a pull fails anyway the launcher builds locally instead — a few minutes the
first time, and everything after it is the same.

## Uninstalling

| | How | Your data |
|---|---|---|
| Windows | **Settings → Apps → Daedalus → Uninstall** (or *Uninstall Daedalus* in its folder) | It asks *Delete your Daedalus data as well?*, **No** by default. A silent uninstall (`/S`) keeps it; `/S --remove-data` deletes it. |
| macOS | Drag **Daedalus** from Applications to the Bin | Kept. |
| Linux, `.deb` | `sudo apt remove daedalus` | Kept. |
| Linux, AppImage | Delete the file | Kept. |

The Windows uninstaller closes Daedalus the way you would — the window first, so the launcher stops
the agent — and runs `daedalus-desktop uninstall` before it removes the program: in Docker mode that
removes the containers and networks (the volumes too when you delete the data), in native mode it
stops whatever of the installation still runs (and removes the downloaded runtime and the local
state when you delete the data). It removes the `daedalus://` registration when that still points at
this installation, and the Chrome connector if you registered one.

To remove the data by hand afterwards, on any system: run `daedalus-desktop uninstall --remove-data`
before removing the application, or delete the per-user folder ([The folder](#the-folder)) and the
`.daedalus-update/` beside it — the copies of the data an update kept — and, in native mode, the
runtime and local state folders:

| | Runtime | Local state |
|---|---|---|
| Linux | `~/.cache/daedalus/<name>-<hash>` | `~/.local/state/daedalus/<name>-<hash>` |
| macOS | `~/Library/Application Support/Daedalus/Runtime/<name>-<hash>` | `~/Library/Application Support/Daedalus/State/<name>-<hash>` |
| Windows | `%LOCALAPPDATA%\Daedalus\Runtime\<name>-<hash>` | `%LOCALAPPDATA%\Daedalus\State\<name>-<hash>` |

where `<name>-<hash>` is the data folder's name and a hash of its path, so two installations on one
machine never share them. Docker's images are removed with `docker image prune -a`.

Your projects are **not** in the data folder: a project is a folder of your own that the installation
only ever pointed at, and nothing here deletes one. What an agent wrote inside it stays there — the
files it was asked to make, and the five directories listed under [Projects](#projects) — so a
project folder you are finished with is cleaned up by deleting those, in the folder itself.

## Building it yourself

`./build.sh` cross-compiles the launcher for all five platforms into `dist/` inside the Go container
— it is plain Go, with no C in it — so the only dependency is Docker here as well:

```bash
cd desktop
./build.sh            # GO_IMAGE=golang:1.23 by default; VERSION= to stamp a version
```

The application is built with electron-builder from `shell/` (`electron-builder.yml` is the whole
configuration: the installers, the archives, the icon, the protocol). `shell/build.sh linux` builds
the `.deb`, the AppImage and the unpacked folder on a Linux machine; `shell/build.sh windows` builds
the installer under Wine in a container. Both stage the launcher, browserd and the Mini App from this
tree first and leave ptyd out (it needs Zig; host terminals are then unavailable). They stage
agent-desktop as the release does, which needs `gh` 2.49 or later for the provenance check;
`DAEDALUS_AGENT_DESKTOP_ATTESTATION=skip` checks the digests alone, for a build that is only tried.
The macOS application needs a Mac. The release workflow builds all of it, ptyd included, and tests each
installer on its own system before anything is published.

To try the application against a launcher you built, `DAEDALUS_ENGINE=/path/to/daedalus-desktop npm
start` in `shell/`.

The module has one dependency outside the standard library — `golang.org/x/sys`. Tests:

```bash
docker run --rm -v "$PWD":/src -w /src -e GOFLAGS=-mod=mod -e GOCACHE=/tmp/gocache -e GOMODCACHE=/tmp/gomod golang:1.23 \
  sh -c 'go vet ./... && go test ./...'
(cd shell && npm ci && npm test)
```

## Signing releases

Releases are signed with the project's minisign key, on the operator's machine, after the workflow
has built them into a draft: [SIGNING.md](SIGNING.md). There is no operating-system code signing —
no Authenticode certificate for Windows and no Developer ID for macOS; the macOS application is
signed ad-hoc, which is what lets Apple Silicon run it at all. The same holds for agent-desktop
inside it (see [Computer use](#computer-use)): signed with the bundle on macOS, unsigned on Windows
like everything else there, and covered by `SHA256SUMS` and its signature with the rest of the
package. [Get it](#get-it) says what each system asks on the first opening because of that.
