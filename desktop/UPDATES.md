# Updating a desktop installation

How a desktop installation learns about a new launcher release and moves to it, and how it moves
the code its stack runs. One spec, two thin installers (`install.sh` for macOS and Linux,
`install.ps1` for Windows) and one mechanism that lives in the launcher itself and is the same code
on all three systems.

**The invariant.** Nothing that changes what the stack runs — a new launcher, new checkouts, the
app's migrations on the start after them — happens before the data folder is protected: on Linux
with ext4 it is switched to a fenced copy while the kernel keeps every writer out, and the folder
as it was is kept whole ([the writer fence](#the-writer-fence-linux-ext4)); everywhere else it is
backed up and the backup read back against its manifest. A new launcher's own files are kept
aside as well. A failure after that point puts the data and the launcher back the same way. Where
that cannot be promised, the command refuses and changes nothing. That holds for `upgrade`, for
the installers' bridge from launchers that predate `upgrade`, and for `update`. Docker mode cannot
promise it yet and is refused by all three.

## Two versions, not one

| What | Version | Moved by |
|---|---|---|
| the application (the Electron window, `Daedalus.exe`/`Daedalus.app`/`daedalus`) and the launcher beside it (`daedalus-desktop`, `ptyd`, `browserd`, `deskd`, `tunneld`, the Mini App build) | the `desktop-vX.Y.Z` release it came from | an installer (`Daedalus-Setup-x64.exe`, the `.dmg`, the `.deb`, the AppImage) or `install.sh` / `install.ps1` on a fresh machine; `daedalus-desktop upgrade` (the application's **Install and restart**, or the installers' bridge) afterwards |
| the code the stack runs (the two checkouts, and in Docker mode the images) | on the first start, the release's own commit from the seed it carries (`seed.go`) — the tip of `main` for a launcher without one; afterwards the tip of `main` and `:latest` when fetched (`repos.go`, `docker.go`) | the first start; the first start after an installer was run over an older installation ([the catch-up](#an-installer-over-an-older-installation)); `daedalus-desktop update`; the last step of an upgrade |

A release pins only where a first run starts: the seed in every package holds both checkouts at
the release's commit, and the runtime and the packages for it, so a first run downloads nothing.
After that every installation moves to the newest `main` whenever `update` runs, and an upgrade ends
by doing the same. The release signature (SIGNING.md) covers the seed with the rest of the package;
the checkouts `update` fetches are fetched over TLS and signed by nobody.

The app's database migrations run on the start that follows a change of the checkouts. They are
treated as irreversible: the only way back is the data as it was before.

### An installer over an older installation

`Daedalus-Setup-x64.exe`, the `.deb`, the `.dmg`, the AppImage and an archive unpacked by hand
replace the application and nothing in the data folder. Until 1.0.0-rc.2 that left the checkout,
its supervisor, its environment and its core where they were while the new app build went in over
them: the new app over the old host, and 404 for everything the old host did not have. Now the
first native start compares the checkout with the release the application carries (`catchup.go`)
before it starts anything:

- where the checkout was last brought to is the newest commit the launcher made in it — its
  subject names the published commit (`the release's daedalus at …`, `the published main at …`)
  and its author date is that commit's time; a launcher from before rc.2 dated it at the move;
- the seed lists every commit the release was built on (`code/daedalus.history`). A checkout at
  the release's commit is level; at one of the listed commits it is behind; at any other it is
  ahead — a later `main`, or the agent's own — and is never moved back. A checkout whose commit
  is not named is compared by date, behind only when its date is strictly earlier than the
  release's; a pre-rc.2 date is the move's and never earlier than the tree it moved to, so the one
  mistake possible is to leave an old checkout alone, never to move a newer one back;
- behind, the checkout is moved by `update` itself with the seed's code in place of a download:
  the environment is built beside the running one offline from the seed's package cache, the
  agent core's wheel for the machine included; the stack is stopped and the data protected; the
  agent's uncommitted edits to tracked files become a commit of their own and the release's tree
  the next one; the new version must answer on its own boot id; a failure puts the data and the
  checkout back. An installation from before the core became a wheel builds without its
  `protocore-exp` folder, which is left on disk, and migrates its database on the same start;
- the launcher hands its own app build to the supervisor (`DAEDALUS_BAKED_APP`) only for a checkout
  level with the release or ahead of it, and a native supervisor uses no other: a checkout that
  could not be moved keeps its own app with its own host. With no seed, or no launcher commit to
  read, the build goes only to a checkout that has none;
- a catch-up that failed is recorded in `runtime/installed/catch-up.json` and not tried again for
  the same release — each attempt backs the data up first — and the page says why. Removing the
  file tries again on the next start; **Update** moves the code over the network as before.

Docker mode is not caught up: the launcher does not move a Docker installation's code at all yet
(below), and its supervisor puts the image's app in place only in a checkout with no build, so an
installer over a Docker installation leaves the old app with the old host.

### The guest door and the public address across versions

The door is Python in the checkout and starts under a launcher that moves apart from it, and `tunneld`
ships with the launcher while the host that follows it moves with the checkout. Each pair has to meet any
age of the other:

| Launcher | Checkout | What happens |
|---|---|---|
| new | new | the door runs, the settings section works |
| new | older than the native door | the launcher sees no `deploy/guestd/confine.py` and starts no door; the app says the door is off, as before |
| old | new | no `GUEST_RUN_DIR`, so no door; `/api/tunnel` answers 404 and the section says to update the desktop app |
| a build with no `tunneld` | any | the section says so; nothing else notices |

An address left on is brought back by the next start. `upgrade` stops it with the rest, so a public address
goes dark for the length of an upgrade.

## Finding out

- A running launcher checks the repository's releases 30 s after it starts and every 12 h after
  that, anonymously, at `https://api.github.com/repos/<owner>/<repo>/releases`. A release counts
  when it is newer than the running one by semver precedence, not a draft, and has this machine's
  archive **and** `SHA256SUMS` attached, and not flagged a pre-release on GitHub. The tag may carry
  a pre-release suffix (`desktop-v1.0.0-rc.1`): unflagged, it is a full release, offered to any
  older launcher — `0.26.0` is offered `1.0.0-rc.1`, `1.0.0-rc.1` is offered `1.0.0-rc.2` and
  `1.0.0`, `1.0.0` is not offered `1.0.0-rc.2` — and the newest complete one wins. GitHub's
  pre-release flag is the operator's switch: a release he flags, plain or suffixed, is offered to
  nobody. Launchers on 0.25.0 and older read only a plain `desktop-vX.Y.Z` and never see a suffixed
  tag.
- What the operator sees — every one of them with the **exact command for this machine**, the
  launcher's own path and data folder quoted for its shell (`'…/daedalus-desktop' upgrade --data
  '…/data'`, on Windows `& '…\daedalus-desktop.exe' upgrade --data '…\data'`):
  - an **entry in the app's own notification centre**, once per release
    (`daedalus/extensions/launcher_updates.py`): the app reads the launcher's `/api/status` through
    the launcher bridge every 30 minutes and posts it; which release was announced is kept in the
    state folder, so a restart does not repeat it. Tested at the service level (the entry is
    posted with its text); the notification centre's own rendering is the app's existing UI and was
    not re-rendered for this;
  - a **desktop notification**, once per release — recorded as shown only once it was shown, so a
    machine whose notifications failed is asked again at the next check;
  - a **card on the launcher's status page**, rendered and read back in a headless Chromium
    (`DAEDALUS_BROWSER_TEST=1`);
  - a line in the launcher's log and `upgrade` (with `command`) in `/api/status`.
- In the desktop application the card has an **Install and restart** button
  ([below](#from-the-application)); without the application the upgrade runs in a terminal with the
  launcher closed, as the card says.
- It is never installed by the check. `daedalus-desktop check-update` does the same check once,
  in a terminal. A dev build never checks; `DAEDALUS_UPDATE_CHECK=off` turns it off.
- `DAEDALUS_RELEASES_API` points it at another repository's API (or a fixture). Addresses must be
  `https`, or `http` to loopback.

## The desktop application

Since the application, a release's archive is the whole application unpacked — the Electron
executable and its folders, with the launcher, its daemons and the Mini App beside it — under the
names every launcher since v0.10 looks for (`daedalus-desktop-windows-amd64.zip`,
`Daedalus-macOS.zip`, `daedalus-desktop-linux-<arch>.tar.gz`). Nothing about `upgrade` changed for
it: the archive's top-level items are swapped in as before, now a few dozen of them instead of
four, and a rollback moves the ones that were new to `rejected/` as it always did. One of them is
the seed (`seed/`, a hundred-odd megabytes of archives a first run unpacks): it is swapped like the
rest, which makes the launcher's part of the backup an upgrade takes that much larger — a few
seconds more to write and read back — and a new release's package cache is laid over the old one on
the start that follows. So an
installation from any older archive upgrades into the application with its own `upgrade` or the
installers' bridge, and the per-user Windows install (`%LOCALAPPDATA%\Programs\Daedalus`) and
`/Applications/Daedalus.app` are upgraded in place the same way: both are folders the operator may
write.

The installers (`Daedalus-Setup-x64.exe`, `Daedalus-macOS.dmg`, the `.deb` and the AppImage) are for
the first install. They are listed in `SHA256SUMS` and covered by the one signature with everything
else, but they check nothing themselves — the operator checks the one they downloaded
([SIGNING.md](SIGNING.md)) — and the application never runs one to update itself: every update it
installs goes through `upgrade`, which refuses a release the project's key did not sign and protects
the data first. electron-updater was not used for that reason: its check is a hash in a file the
release would publish unsigned, its Windows check wants an Authenticode certificate there is none
of, and it would replace the application with neither the data protected nor a way back.

### From the application

The card's **Install and restart** posts `/api/action/upgrade`; the launcher, which cannot replace
itself while it runs, tells the application (`{"event":"upgrade"}`, shell.go). The application stops
the launcher the way closing the window does — the agent stopped, the installation lock let go —
starts `daedalus-desktop upgrade --yes --from-app --data <data>` on its own, with no window and no
console, and exits. The upgrade is then exactly the one above, with its output in the local state's
`logs/upgrade.log`; when it ends — committed, rolled back or refused — it opens the application again
from the installation folder, which is the new version or the one put back, and that start says once
how the upgrade ended (the page's log and a notification). Docker mode is refused as everywhere, and
the card offers no button there.

The application does not stay open during the swap on purpose: on Windows a running Electron holds
files in `resources\` and `locales\` open without the sharing a rename needs, and a swap that fails
half-way is a rollback for nothing.

### A copy that cannot replace itself

The `.deb` installs into `/opt/Daedalus`, which only the administrator may write, and an AppImage
runs from a read-only image. `upgrade` refuses both before it asks or writes anything, and says to
install the new release's own file the way the first one was installed; the card says the same and
links the release. Installing a new `.deb` (or replacing the AppImage) replaces the application and
the launcher, and nothing else: the data, the checkouts and what the stack runs stay as they were
until the next `update`, which protects the data as always.

### Where the data lives, and the move to it

The data folder is the per-user one (`%LOCALAPPDATA%\Daedalus\data`,
`~/Library/Application Support/Daedalus/data`, `~/.local/share/daedalus/data`), not `data/` beside the
launcher: the folder the launcher is in is the one an installer or an upgrade replaces. A launcher
started without `--data` uses the per-user folder once it holds an installation, otherwise `data/`
beside its executable (or beside `Daedalus.app`) if that holds one, otherwise the per-user folder.

The first **ordinary start** of an installation found beside the executable moves it to the per-user
folder (`relocate.go`); no other command moves anything, so `upgrade --data …`, the bridge and an
`update` from a terminal all work on the folder where it is, and an upgrade's `--finish` (always
given `--data`) never moves it mid-upgrade. The move:

- refuses, changing nothing, while an upgrade or update is unresolved or a switch did not finish (the
  journal in the old control folder), while a launcher runs on the folder, while the installation
  lock is held, while anything answers on the app's port, while a recorded child of the installation
  still runs (they are stopped first, as before an upgrade), and while any process has a file open in
  it;
- is one `rename` of the data folder, never a copy: a copy is a second installation the moment either
  half starts. Another disk, or a folder something holds open, is a refusal, and the installation
  keeps running from where it is — the launcher's log says why;
- carries the local state (logs, terminal logs, the browser logins) to the new folder's key and
  removes the old runtime, which is a cache keyed to the old path (its venvs hold that path);
- leaves the update control folder beside the old data folder, where the records in it — written
  against the old path — stay true. The copies of the data kept there are the operator's to delete;
  `DATA-MOVED.txt` in the old folder says where the data went and where the kept copies are.

On Windows the lock file inside the folder is open, and a folder with an open file cannot be renamed,
so the lock is let go just before the rename; everything that could take it has been refused by then.

`daedalus-desktop import <folder>` is the same move for an installation anywhere else — an older
archive unpacked into some folder, while the application was installed fresh by an installer.

## One at a time: the installation lock

Everything that runs the stack or changes the installation holds `<data>/upgrade/.lock` — an
operating-system lock (flock; on Windows a file opened with no sharing), which goes away with the
process that held it, however it ended:

- the **launcher**, from its start until it exits;
- an **upgrade**, from its first step to its commit or rollback. It also takes a second lock,
  `<data>/upgrade/.finish-lock`, at the same first step, and hands it to the new launcher's `--finish`
  as an inherited descriptor — the same open lock, held by both processes (on Windows an inherited
  handle to the file opened without sharing). There is no moment of hand-over when nobody holds it,
  and if the old launcher dies (kill -9, OOM) `--finish` still holds it: a `--rollback`, `start`,
  `stop` or `update` started then is refused until `--finish` has committed or rolled back. Whoever
  takes the installation lock also requires the finish lock to be free. `--finish` refuses to run
  without the handed-over lock, and before it writes `committed` it checks that the journal is still
  its own (its token, stage `finishing`). Both launchers ignore SIGHUP during an upgrade, so closing
  the terminal window does not stop it half-way;
- an **update** from a terminal, and a **rollback**.

The lock is never waited for. While an upgrade, update or rollback holds it, every other command
(`start`, `stop`, `update`, `setup`, a second `upgrade`, `--rollback`) refuses at once with who holds
it; while a launcher holds it, `update` from a terminal refuses and points at the launcher's own
Update button. The lock file stays after a release (empty): deleting a locked file would let two
processes each hold "the" lock.

## Only its own stack: health and orphans

- **Health.** The launcher gives each start of the supervisor a random `DAEDALUS_BOOT_ID`; the bot
  inherits it and the app echoes it as `X-Daedalus-Boot` on its answers to `/app` and `/app/` — the
  path the health check asks, and no other. The start that decides an
  upgrade's or an update's commit accepts only that answer. An app older than the header (a fork, an
  old checkout) is accepted without it only by an **ordinary** start, and only if the port was free
  when that start began and the supervisor it started is alive — nothing is committed on that. A
  health check with nothing expected on the port refuses outright.
- **Port.** A native start never shares the app's port. Another program holding it is left alone
  and the installation moves to a free port, written to `data/.env` and said in the log
  ([README.md](README.md#the-ports-choose-themselves)); the health check then expects this start's
  boot id on the new port. A bot of this installation's own — one answering with the boot id last
  recorded in the local state folder (`boot-id`) — keeps the port, and the start refuses.
- **A rollback never restores under a running stack.** Its stop is the full one: this launcher's
  own processes, then every process the records confirm (the stack a `--finish` that died had
  brought up included), then the app's port must be quiet. If something still answers there that
  no record confirms, the rollback stops with `rollback-failed` and the data untouched, and says to
  stop the Daedalus processes by hand and run `--rollback` again. `--finish` keeps the finish lock
  to itself: the descriptor it inherited is close-on-exec, so nothing it starts — git, uv, the
  stack — holds the lock after it is gone.
- **Orphans.** Each native child is recorded under `pids/` in the launcher's local state folder with its pid, its program and the
  system's start time for that pid. A launcher that died leaves those records; the next start,
  `stop`, upgrade or update stops every child whose pid, program *and* start time still match, whole
  process group, and waits until they are gone. A pid now used by another process is left alone and
  its record dropped; one that cannot be confirmed is left alone and the command refuses. Not seen:
  a bot whose supervisor died first (it is in a session of its own); the port check catches it, by
  the boot id it answers with.

## Upgrading: `daedalus-desktop upgrade`

With the launcher closed, `daedalus-desktop upgrade [--data DIR] [--yes]`:

1. **Refuses** — changing nothing — in Docker mode (before anything is written), when the lock is
   held, when a launcher is running on the installation, or when a previous upgrade or update is
   unresolved.
2. **Finds** the release and says what will happen. **Waits for `yes`** on the terminal; `--yes`
   answers for a script. No terminal and no `--yes` is a refusal.
3. **Prepares**, changing nothing the installation runs:
   - the archive is checked against `SHA256SUMS` and unpacked into
     `<install>/.daedalus-upgrade/<time>/new/`, refusing any entry that is absolute, climbs out with
     `..`, would be written through a symlink, or is a symlink (except inside the macOS bundle,
     pointing inside it), and refusing an archive that would replace `data` or has no launcher;
   - the stack is stopped, orphans included, and the app's port must be quiet;
   - on Linux, any ServiceStart process still recorded as running is identified by its PID,
     start time, session and working directory, then stopped. A scan of accessible processes'
     cwd and open files refuses the backup if a data writer remains. The same gate runs before
     a rollback restores data. Processes in another protected cgroup cannot always be inspected;
     use a disposable machine for preview and check for foreign data writers first;
   - the next version's checkouts are fetched and their Python environment is built beside the one
     in use (only the third-party packages; the project itself is linked in at the start that
     follows), so a slow download happens before anything stops and a rollback finds the old
     environment untouched;
   - a data folder that still holds `runtime/` (a v0.12 installation) has it moved out, once the
     stack is stopped ([the runtime](#the-runtime-lives-outside-the-data-folder)); the move refuses
     while anything answers on the app's port or any process has its working directory or an open
     file inside the old folder;
   - on Linux with ext4 the data folder is **switched to a fenced copy** and the folder as it was
     is kept whole under `.daedalus-update/<data folder's name>/retained/pre-<op>/` beside it
     ([the writer fence](#the-writer-fence-linux-ext4)); the copy is refused up front when the disk
     has no room for it and a margin, and a refusal of the fence — a writer, a file of another user
     — is final and nothing was changed;
   - elsewhere (Windows, macOS, other filesystems, or `DAEDALUS_DATA_FENCE=off`) the disk must have
     room for about twice the data, plus a margin, and the **backup** is written into `<data>/backups/<time>-<version>/`: `data.tar.gz` (the data
     folder without `runtime/`, `backups/`, `upgrade/` and `launcher.json`) and `launcher.tar.gz`
     (the launcher's files the release replaces), with `manifest.json` naming every entry's kind,
     mode, size and SHA-256. It is **read back** against the manifest. The folder is 0700 and the
     files 0600: it holds the keys.

   Either way only the installation is protected — the database and the rest of `state/`, the
   keys, the configuration, the checkouts — and not the work: `workspaces/` (every session's folder
   and the project folders in it), `worktrees/`, `state/checkpoints/` (the workspaces' snapshot
   stores), `state/models/` (downloaded speech models), `state/tmp/`, `state/upload-staging/` and
   every `node_modules/` in the checkouts (`npm ci` deletes and reinstalls it whenever the app is
   built). An update never changes the work, and copying it made an update with one large session
   take tens of minutes. The backup neither archives it nor touches it on a restore. The fence moves
   it by rename into `.daedalus-update/<data folder's name>/set-aside/` before the switch and back
   into whichever tree is live after it — and after a rollback — so it is never copied, leased or
   kept; a switch that stops before it is back leaves it there, nothing starts, and `update resolve
   --apply` puts it back. A link is kept as a link and never followed, so a project folder linked in
   from elsewhere stays out too; on Windows a junction is passed over. In Docker mode the
   `daedalus-workspaces`, `daedalus-worktrees`, `daedalus-venv`, `daedalus-cache` and
   `searxng-cache` volumes are not archived.

   If any of this fails, what it made — the staging folder, the journal, a backup that did not
   verify — is removed and the installation is as it was.
4. **Swaps** each of the release's top-level items into the installation folder by rename, the old
   one into `old/`. Rename is what Windows allows for a running executable. The journal names each
   item before it moves; a rollback treats an item found in `old/` as moved, whatever the journal
   managed to record.
5. **Hands over** to the new launcher: `upgrade --finish` checks it is the version expected,
   updates the checkouts, starts the stack and waits for the app to answer.
6. **Commits** (older backups pruned to the newest 3; with the fence, older kept copies removed,
   each under a fresh fence) — or, on any failure after the data was protected,
   **rolls back** (a Ctrl+C included: the terminal's SIGINT reaches both launchers; the old one keeps
   waiting instead of killing the new one, and the rollback runs to its end whatever arrives while it
   does): stops the stack and puts the data from before back — with the fence, by the same
   exchange under the same fence, keeping what the new version left as
   `.daedalus-update/<data folder's name>/retained/failed-<op>/` for the operator; with a backup,
   it moves the current data aside into a folder of its own,
   `<data>/upgrade/replaced-<time>-<random>/`, verifies and restores the backup, syncs every
   restored file and folder to the disk and checks the restored tree against the manifest, and
   puts the previous launcher's files back — from `old/`, or from `launcher.tar.gz` when those are
   gone. An upgrade that moved a v0.12 runtime out of the data folder puts it back for the v0.12
   launcher it returns to, logins and terminal state as that launcher left them. A new launcher that does not run at all is rolled back
   by the old one. When the new version fails while the launcher that began the upgrade is alive,
   `--finish` leaves the rollback to it (it holds the installation lock a fenced restore needs);
   when that launcher is gone, `--finish` takes the lock and rolls back itself.

Every step is written to `.daedalus-update/<data folder's name>/upgrade.json` beside the data
folder (the file and its folder fsynced) before the next begins. It is never inside the data
folder: the fence exchanges the whole folder, and a restore would make the journal from before the
update live again — one that says nothing is unfinished. While it says an upgrade or update is
unresolved, or a switch of the data folder did not finish, every command except `upgrade`,
`update status`, `update resolve`, `status`, `logs` and `check-update` refuses and names the
command that settles it. `upgrade --rollback` that finishes exits 0; a rollback cut off after its
restore recognises the data from before at the data folder by its inode and does not restore it
twice. A **rollback that fails** stops where it is, records `rollback-failed`, and prints where the
data from before is, the previous launcher's path and what to do by hand; it never goes on to
start anything.

## From a launcher that predates `upgrade` (v0.12.0 and before): the bridge

A v0.12.0 launcher knows no `upgrade`, no journal and no backup, and it cannot be taught. So the
first step to the new mechanism is taken by the **new** launcher, run by the installer:

1. `install.sh` / `install.ps1` finds an installation with `data/` whose launcher has no `upgrade`.
   It downloads the new release, checks it against `SHA256SUMS`, unpacks it into a temporary
   folder — and replaces **nothing** itself.
2. It runs the new launcher from there: `daedalus-desktop upgrade --bridge --root <install>
   --data <install>/data --archive <download> --sums <SHA256SUMS>`, asking on `/dev/tty` (or with
   `--yes` when `DAEDALUS_UPGRADE_YES=1`). No terminal and no yes: the script stops, nothing changed.
3. The bridge is `upgrade` from step 1, with three extra checks before it prepares anything: the
   installed launcher answers `--version` with a release older than the bridge; the archive is this
   machine's; and the bridge's own executable is byte-for-byte the launcher inside the archive it is
   about to install. It then backs up the data **and the v0.12.0 launcher's files**, verifies both,
   swaps, hands over to `--finish`, and commits or rolls back exactly as above.

Where the bridge cannot go ahead — Docker mode, a running launcher, a version it does not expect,
a backup it cannot write or verify — it refuses and the installation is left exactly as it was.
An interrupted bridge is safe with either launcher in place: the data changes only in `--finish`,
which the new launcher runs, and while the journal says it is unresolved the new launcher refuses
to start. If it is cut off mid-swap with the v0.12.0 launcher back in place (which ignores the
journal), the data has not been touched yet.

A folder with `data/` and no launcher is refused. A launcher with no `data/` beside it has never
run; its files are replaced (moved aside, not deleted) as on a fresh install.

## Updating the checkouts: `daedalus-desktop update`

`update` (the command and the Update button on the launcher's page) moves the checkouts to what is
published and restarts. It keeps the same invariant: the next version's checkouts are fetched and
its environment prepared, the stack is stopped and the data folder checked for writers exactly as
an upgrade does, the data folder is protected (fenced switch or verified backup), the journal
records an update in progress, and only then are the checkouts moved and the stack started. The page's button runs the switch inside the launcher that holds the
installation lock; the launcher hands its lock to the switch and takes the new live tree's lock
back. A start that fails puts the data from before back; a crash
half-way is found on the next start and undone with `upgrade --rollback`. The command or the button
is the yes; there is no second question. The launcher's files are not touched.

The move to `main` is the one move with no prebuilt app beside it: the app the release carries is
the release's, and put over a newer host it is the mismatch the catch-up exists to prevent. So the
prepare also builds the app from the fetched tree with the runtime's own Node (fetched on first
need), before anything stops; a build that fails refuses the update with nothing changed. The move
puts that build in `miniapp/dist` stamped with its commit (`.daedalus-built-from`, `appbuild.go`),
and a start keeps it rather than handing the release's over it for as long as the checkout is
ahead of the release at that commit. When an update started inside the launcher fails after the
stack was stopped, the version from before is started again once the rollback has put it back, so
the app that asked comes back to say why.

### The update channel

A native installation is on **Stable** unless the operator chooses otherwise in Settings → About
(the file `channel` in the data folder): the code moves with signed releases only. On **Beta** the
release check also lists `main`'s newest commits (`GET /repos/<owner>/<repo>/commits?sha=main`, one
anonymous request on the same twelve-hour cadence, and on the app's Check) and compares the head
with the commit the checkout was last moved to; a newer head is offered in the app with what it
brings, and its Update runs exactly the `update` above. The launcher and the application window are
binaries of a signed release and still change only with one, on either channel. Going back to
Stable moves nothing: a checkout ahead of the release stays where it is (the catch-up never moves
one back) until a release that contains its commit catches it up. Docker mode has no channel.

The other path that restarts the stack onto new code — **Apply**, onto the agent's own committed
change — is unchanged: the supervisor checks the commit on a detached copy first and keeps the
running code when the checks fail. It takes no data backup.

## Docker mode: refused, on purpose

In Docker mode the database lives in volumes, and the next start pulls `:latest` again whatever a
rollback puts back. The code that archives and restores the project's volumes through a throwaway
container, and points `:latest`/`:browser` back at the previous image ids, is in
`docker_backup.go` and unit-tested with a fake `docker`. It has **not** been run against real
volumes. So `upgrade`, the bridge and `update` all refuse Docker mode with nothing changed, and
there is no flag to go around that.

The manual path for a Docker installation, until that changes, is a backup the operator takes and
checks, and then the move done by hand:

```sh
cd <install>                     # the folder with data/ in it
./daedalus-desktop stop
mkdir -p data/backups/manual && chmod 700 data/backups/manual
for v in $(docker volume ls -q --filter label=com.docker.compose.project=daedalus); do
  docker run --rm --network none -v "$v":/from:ro -v "$PWD/data/backups/manual":/to \
    --entrypoint sh ghcr.io/anchor-inference/daedalus:latest -c 'tar -czf "/to/$1.tar.gz" -C /from .' sh "$v"
done
tar -czf data/backups/manual/data.tar.gz --exclude=./backups --exclude=./runtime -C data .
docker image inspect --format '{{.Id}}' ghcr.io/anchor-inference/daedalus:latest ghcr.io/anchor-inference/daedalus:browser \
  > data/backups/manual/images.txt
for f in data/backups/manual/*.tar.gz; do tar -tzf "$f" >/dev/null || echo "BROKEN: $f"; done
```

Then the images: `docker compose -f data/daedalus/deploy/compose.yaml -f data/compose.desktop.yaml
--env-file data/.env --project-name daedalus pull` (add `--profile telegram` when Telegram is set
up) and `./daedalus-desktop start`. Moving the **checkouts** by hand is what `update` did (fetch the
tarball of `main`, replace the tracked files, commit); there is no shorter manual equivalent, so
until Docker mode is covered a Docker installation either stays on its checkouts or its operator
runs a v0.12.0 launcher's `update` — which has no backup of its own, which is why the one above
comes first. To put it all back: stop, restore each volume from its archive with the same kind of
container, `docker tag` the ids in `images.txt` back to their references, restore `data/` from
`data.tar.gz`, and start.

Lifting the refusal needs this proven on disposable volumes and images, and a start that does not
pull over a rolled-back image (pinned image tags do that).

## Installers

`install.sh` (macOS, Linux) and `install.ps1` (Windows) do the same thing:

- pick the release the launcher would offer: the highest `desktop-vX.Y.Z`, with or without a
  pre-release suffix, by semver precedence (`0.25.0 < 1.0.0-rc.1 < 1.0.0-rc.2 < 1.0.0-rc.10 <
  1.0.0`), that is neither a draft nor flagged a pre-release on GitHub (`install.sh` reads the
  listing without a JSON parser, whatever the order of its keys; tested with GitHub's order, sorted
  keys, and three awks);
- download the archive and `SHA256SUMS` and compare;
- **fresh folder**: unpack into `./Daedalus` (`DAEDALUS_DIR`);
- **installation with data, launcher has `upgrade`**: hand over to it and change nothing — the data
  beside the launcher, or in the per-user folder once a start has moved it there;
- **installation with data, launcher has `upgrade` but cannot read the chosen tag** (a suffixed tag,
  and a launcher older than `desktop-v1.0.0-rc.1`, the first that reads one): its own `upgrade` would
  find nothing newer, so the bridge does it instead, with the same yes, protection and rollback;
- **installation with data, launcher predates `upgrade`**: the bridge, above;
- they never replace a file of an installation with data themselves, and never kill a running
  launcher (they refuse instead).

`install.ps1` never calls `exit` in the user's session: under `irm … | iex` that would close the
window with the message in it. Failures are thrown, caught once, printed and left in
`$LASTEXITCODE`; the launcher runs through `Start-Process -Wait` so its question and output go
straight to the console. Not yet run anywhere (no PowerShell here).

The one-line bootstrap is transparent, not self-updating: the script is fetched from `main` each
time and does nothing a reader cannot see.

## The writer fence (Linux, ext4)

A backup taken from a folder is a copy of what was in it when it was read; a process that writes
through a shared mapping a moment later is in neither the backup nor the check. The fence closes
that gap with the kernel's own means, without privileges:

- a **read lease** on every file of the data folder: the kernel refuses it while anyone holds the
  file writable (a descriptor or a shared mapping, even one whose descriptor is closed), and a new
  writer blocks in `open()` until the switch lets go — it answers at once, so the writer waits
  milliseconds; the lease belongs to the inode, so a second name elsewhere changes nothing;
- **inotify** on every directory, watched before it is listed, for what leases do not cover;
- every **sweep** also compares each file's size, link count, metadata, inode flags and extended
  attributes, which catches a truncation, a chmod, a chattr or a setxattr through any name.

The data folder is copied through the held descriptors, the copy fenced and compared, and the two
exchanged by one `renameat2(RENAME_EXCHANGE)`; the processes of this user are scanned (every
thread) for a foothold in the old tree, and a last sweep precedes the commit. Anything found before
the exchange refuses (`REFUSED`, exit 3); after it, the exchange is undone (`ROLLED_BACK`, 4). A
state the fence cannot trust — root, a container, CAP_LEASE, file leases off, another filesystem,
a file of another user, a special file, inode flags, a mount inside the folder, a folder that still
holds `runtime/` — refuses before anything changes (`FAIL_CLOSED`, 5). A third party who exchanges
or renames the trees stops the switch without anything being filed as ours. Every attempt writes a
report to `.daedalus-update/<data folder's name>/reports/` (fsynced) before it returns. Each data
folder has a control folder of its own under `.daedalus-update/`: two data folders in one parent
never see each other's copies or switches.

**A committed switch survives a power cut.** The copy is written to the disk (`syncfs`) before the
exchange, and the exchange (both folders it changed) before anything is decided on it; a kept tree
is filed under a record written before the exchange, and the rename that files it is synced too. A
sync that fails before the exchange refuses with nothing switched; after it, the exchange is
undone. Without the first of these, a power cut in the half minute after a switch — before the
kernel writes the copy's pages back on its own — left every file of the live data empty under a
journal that said committed, with the one whole copy filed for removal.

**Space** is checked before the copy: every file written out whole plus a margin of 512 MiB or a
tenth of the copy, whichever is more; too little refuses with nothing written. A copy the disk
filled up half-way is removed at once, before anything else, without a record having to fit first.

The tree from before is kept under `.daedalus-update/<data folder's name>/retained/`, beside the
data folder, and is removed only under a fresh fence and after a full comparison with the manifest
recorded when it was kept: any difference keeps it (`RETAINED`); a doubt after unlinks have begun
is reported as `LOST_POSSIBLE`. Age is a reason to try, never a reason to delete. A removal that
was cut off leaves the rest of the tree in the trash, with its record saying so; the next one goes
on from there, and what is left must still match the record. After an update commits, the copy from
before the update before it goes, and of the copies failed updates left (`failed-*`) only the
newest stays — the older ones were superseded by the data carried forward since; a copy a late
write may have reached never goes on its own. The launcher's page shows each kept copy with its
size and removes one on request, under the same fence, except the copy an unfinished update still
needs.

- `daedalus-desktop update status [-v]` lists every kept copy with its reason, anything in the
  control folder without a record, in the trash or left beside the data folder, a possible late
  write or loss, a switch or an update that did not finish with the command that settles it, and
  exits non-zero when something needs the operator. The processes the last switch could not
  inspect are counted; `-v` lists them. The launcher's page shows the same in a card of its own.
- `daedalus-desktop update resolve [--apply]` settles a switch that stopped half way (a crash, a
  power cut): it says which tree is at data and where the other one is, and with `--apply` files the
  other one for the operator. Whatever is at data stays live and untouched; nothing is deleted.
- `DAEDALUS_DATA_FENCE=auto` (the default) uses the fence wherever it is available; `off` takes the
  verified backup on Linux too. A fence that is available and refuses is final — the backup is
  never the fallback for a refusal; a refusal that will not go away by itself (a special file, a
  file of another user, more files than the fence can hold) says so and names `off`. A data folder
  that is a symlink or a mount of its own is one the switch could only refuse, so it takes the
  backup from the start.

It needs, per file of the data folder, two open descriptors for the length of a switch (the
launcher raises its own limit to the hard one and refuses when that is not enough) and one inotify
watch per directory. A switch of an installation with about 8 000 files and 520 MB took 7–11 s on
the test machine.

## The runtime lives outside the data folder

The runtime (uv, Python, the environments, uv's cache, the extras) is a cache, and the launcher's
local state (logs, child records, the daemons' endpoints and tokens, terminal logs, the browser
profiles, the supervisor's socket) belongs to this machine: neither is data, and neither is copied
or fenced by an update.

| | runtime | local state |
|---|---|---|
| Linux | `$XDG_CACHE_HOME/daedalus/<key>` (`~/.cache/...`) | `$XDG_STATE_HOME/daedalus/<key>` (`~/.local/state/...`) |
| macOS | `~/Library/Application Support/Daedalus/Runtime/<key>` | `…/Daedalus/State/<key>` |
| Windows | `%LOCALAPPDATA%\Daedalus\Runtime\<key>` | `…\Daedalus\State\<key>` |

`<key>` is the data folder's name and a digest of its path, so two installations never share one.
macOS does not use `~/Library/Caches`, which the system may empty under a running agent. A data
folder from before the move still has `runtime/`: the launcher moves it out once, under its lock —
the logs, the terminal state and the browser profiles are copied and checked, then the old folder
is set aside next to the new runtime (or removed when it is on another filesystem); the interpreter
and the environments are rebuilt, because a moved venv keeps its old paths. The move can be cut off
anywhere and run again: each tree is copied under a `.partial` name and renamed into place only
when whole, and where the new place already holds state, the one changed last stays live and the
other is kept beside it. A runtime set aside is removed once an update or upgrade has committed.
Environments are kept one per dependency lock under `envs/`, so a rollback finds the old one as it
was.

## What the checks do and do not prove

- Signing: [SIGNING.md](SIGNING.md). The launcher, `install.sh` and `install.ps1` carry the
  project's release key and verify an Ed25519 signature over `daedalus-release <tag>\n` +
  `SHA256SUMS` before anything from a release is unpacked or run; a release without one is refused,
  and a newer release that is not signed is named as such, not passed over as "nothing newer". The
  installers themselves arrive unsigned over TLS, so a first install is authenticated only by the
  user comparing the fingerprint they print with the one in the README and the release notes.
- `SHA256SUMS` proves the download is the file the release lists; the signature over it proves who
  published the list. Neither covers the checkouts, which `update` and the end of every upgrade fetch
  from `main` over TLS. The launcher binaries carry no OS code signature on Windows and Linux and are
  ad-hoc signed on macOS unless the Apple secrets are present; OS code signing is out of scope for
  the preview.
- The backup manifest proves the backup is the copy taken and that a restore reproduced it. It is
  not an integrity record against someone who can write the data folder.
- The release source is fixed to `https` (or loopback `http`); redirects that leave `https` are not
  followed. `DAEDALUS_RELEASES_API` / `DAEDALUS_DOWNLOAD_BASE` change the source, and say so.

## Tests

- Unit (`go test -tags nowebview ./...`): `release_test.go`, `backup_test.go`, `upgrade_test.go`,
  `bridge_update_test.go`, `installer_test.go`, `signing_test.go`, and `live_test.go` — the last on
  live processes (this test binary re-run as a helper): the lock held by another process and freed by
  its SIGKILL, two upgrades at once, `update` refused while a launcher holds the installation, health
  accepting only this start's boot id, a foreign 200 without one after the port check (the race),
  an orphaned stack found and stopped, a reused pid never killed. `ports_test.go` holds the default
  ports with listeners of its own: a first setup and a start move off them with the other program
  untouched and the app coming up on the new port, a bot of this installation's own keeps its port
  and the start refuses, and a moved port stays put across restarts.
- Go smoke (`DAEDALUS_SMOKE=1 go test -tags nowebview -run TestSmoke -v .`, Linux): the v0.12.0
  launcher built from its tag and two new ones as separate processes, releases from an httptest
  server on loopback, `install.sh`: the bridge and its byte-for-byte rollback; **two upgrades
  started together** (the second, `stop`, `--rollback` and `update` refused within milliseconds; the
  first's staging and the data untouched; the first committed with one backup); **SIGKILL** of both
  launchers while migrating, then `--rollback`; **Ctrl+C** (SIGINT to the process group) while
  migrating, and twice while the data is being restored — each a clean `rolled-back`, one
  `replaced-*`, the installation byte-for-byte as before; `update`; the installer handing over.
- Shell smoke (`desktop/upgrade-smoke.sh`): the same end to end through `install.sh`, 22 checks.
- Python (`tests/unit/test_launcher_updates.py`): the app's announcement (once per release, with
  the command, in the operator's language) and `X-Daedalus-Boot` on `/app` and `/app/` only.
- Browser (`DAEDALUS_BROWSER_TEST=1`): the launcher page's cards (the upgrade and the kept
  copies, the latter in English and Russian), rendered and read back.
- The fence (`fence*_test.go`, Linux, ext4; `DAEDALUS_FENCE_REQUIRE_EXT4=1` makes a skip a
  failure): writers held and arriving at each step, every change through a second name, the
  runtime guard, overflow at each phase, foreign exchanges, crashes and `update resolve`, removal
  races, and the update and upgrade taking the fence (`protect_linux_test.go`). The switch's
  guarantees are checked against their own removal by `fence_mutations.py`, which must turn every
  targeted test red. `DAEDALUS_FENCE_LONG=1` waits out the kernel's lease-break-time.

## Checking on a real, disposable native installation

Done on Linux, on a throwaway ext4 filesystem with its own home folder (never on the operator's
installation): a clean install through the setup page, the Update button and `update`, a new version
that does not come up (rolled back), a switch killed half way and settled with `update resolve`, and
the published v0.12.0 bridged to this launcher, with and without a new version that fails its health
check. Not done: the same on disposable macOS and Windows machines. The procedure, for a throwaway
machine or user account with nothing else of Daedalus on it, with network access:

1. Install the published v0.12.0 with the current one-liner (`DAEDALUS_DIR=$HOME/dx/Daedalus`),
   run it in native mode, skip the key, and let it reach "the app is up". Create one conversation so
   the database is not empty. Close it.
2. Build a candidate release from this branch (`build.sh`, or `go build -ldflags "-X
   main.version=desktop-v0.13.0-rc"` renamed to a plain `desktop-v0.13.0` tag in a local fixture),
   pack it like the workflow does, and serve it with `python3 -m http.server` on loopback;
   `DAEDALUS_RELEASES_API` and `DAEDALUS_DOWNLOAD_BASE` point `install.sh` at it.
   Before every step: `pgrep -a` shows no `daedalus`, `supervisor`, `ptyd` or `browserd` process,
   and at least three times the size of `data/` is free.
3. Run `install.sh` again: the bridge. Pass: the real `update` + start + `WaitReady` succeed; `curl -sI 127.0.0.1:<API_PORT>/app`
   shows `X-Daedalus-Boot` equal to the `DAEDALUS_BOOT_ID` in the supervisor's environment
   (`/proc/<pid>/environ`) and `ss -ltnp` names a process of that supervisor's session;
   `data/backups/*/manifest.json` verifies with the Python check from the smoke, the conversation is
   still there.
4. Force a failure (e.g. `chmod 000` the venv's python after the backup, or point
   `DAEDALUS_GIT_REMOTE` at a repository whose main does not start) and repeat: pass is the v0.12.0
   launcher and the data back byte-for-byte and v0.12.0 starting normally.
5. `update` with and without a forced failure on the upgraded installation.
6. Delete the VM. Then the same on disposable macOS and Windows machines (not the operator's):
   the bundle swap and Gatekeeper, and on Windows the rename of the running `.exe` and
   `install.ps1` under PowerShell 5.1 and 7.

## Left to do (no-go for users until done)

- Real macOS and Windows machines (above). The launcher's tests run on both in CI (`desktop.yml`,
  the `platforms` job), `install.ps1` among them under Windows PowerShell; each installer is
  installed, started and removed on its own runner. What none of that covers: Gatekeeper and the
  bundle swap, an `upgrade` from the application on Windows end to end (the rename of a running
  Electron's files is avoided by closing it, not proven), and a real stack on either.
- The app's notification centre was not rendered with the new entry.
- Docker mode.
