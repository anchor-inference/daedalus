package main

// The catch-up: an installation brought up to the release it was installed from.
//
// An installer run over an existing installation — Daedalus-Setup-x64.exe, the .deb, the .dmg, an
// AppImage or an archive unpacked over the old one — replaces the launcher and the app build it
// carries, and nothing else: the checkout in the data folder is the agent's, possibly with its own
// work in it, and the launcher used to leave an existing one alone until Update moved it. The
// supervisor, meanwhile, put the newer app build in place on the next start, because the build the
// checkout had predated the installation. The result was a new app over the old host, its
// supervisor, its environment and its core: every call the new app made to an endpoint the old host
// did not have answered 404.
//
// So a native start first asks where the checkout stands against the release the launcher came
// with (the seed, seed.go), and when it is behind, moves the checkout, the environment and the app
// to that release together — offline, from the seed's code and package cache — through the same
// update an operator's Update button runs (update.go): the stack stopped, the data protected first,
// the agent's edits kept as a commit, the new version required to come up on its own boot id, and
// the data and the checkout put back when it does not. A checkout that is level with the release or
// ahead of it — moved on by a later update or by the agent's own work — is never moved back.
//
// Where the move cannot be made, the installation runs on as it was, and the launcher withholds its
// own app build from the supervisor (appBundleEnv), so the old app stays with the old host: the
// mixed state is what this exists to prevent, and a failed catch-up must not create it either.

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

// codePosition is where a checkout stands against the release the launcher was installed from.
type codePosition int

const (
	// positionUnknown: there is no release to compare with (a launcher without a seed, a fork's
	// remote), or no launcher ever moved this checkout, so nothing says where it stands.
	positionUnknown codePosition = iota
	positionBehind
	positionLevel
	positionAhead
)

func (c codePosition) String() string {
	switch c {
	case positionBehind:
		return "behind"
	case positionLevel:
		return "level"
	case positionAhead:
		return "ahead"
	}
	return "unknown"
}

// codeMark is a published commit and its time: what a release carries, or what a checkout was last
// brought to. Either half may be missing.
type codeMark struct {
	Commit string
	At     time.Time
}

func (m codeMark) describe() string {
	switch {
	case m.Commit != "" && !m.At.IsZero():
		return shortCommit(m.Commit) + " of " + m.At.UTC().Format("2006-01-02 15:04")
	case m.Commit != "":
		return shortCommit(m.Commit)
	case !m.At.IsZero():
		return "a tree published by " + m.At.UTC().Format("2006-01-02 15:04")
	}
	return "an unknown tree"
}

// moveSubject is how codeMark finds the commit in the subject of a move's commit (moveMessage).
var moveSubject = regexp.MustCompile(` at ([0-9a-f]{7,40})$`)

// checkoutMark reads where a checkout was last brought to by a launcher: the newest commit of the
// launcher's own in its history (commitMove). Its subject names the published commit when the
// launcher that made it knew it; its author date is that commit's time for a launcher that records
// it, and the moment of the move for one from before — which is never earlier than the tree it
// moved to, so a checkout found older than a release by that date is older than it for certain.
// found is false for a checkout no launcher has ever committed to.
func checkoutMark(ctx context.Context, git gitRunner, name string) (codeMark, bool, error) {
	out, err := git(ctx, name, "log", "-1", "--fixed-strings", "--author="+launcherAuthor, "--format=%aI%x00%s")
	if err != nil {
		return codeMark{}, false, err
	}
	line := strings.TrimSpace(out)
	if line == "" {
		return codeMark{}, false, nil
	}
	date, subject, _ := strings.Cut(line, "\x00")
	var mark codeMark
	if at, err := time.Parse(time.RFC3339, strings.TrimSpace(date)); err == nil {
		mark.At = at.UTC()
	}
	if match := moveSubject.FindStringSubmatch(strings.TrimSpace(subject)); match != nil {
		mark.Commit = match[1]
	}
	return mark, true, nil
}

// decidePosition is the rule, in order:
//
//  1. no release to compare with, or no record of the checkout: unknown, and nothing is moved;
//  2. the checkout was brought to the release's own commit: level;
//  3. the checkout names its commit and the release lists the commits it was built on: behind
//     when the checkout's commit is one of them, ahead when it is not (a later commit of main, or
//     one the release never had — either way not something to move back from);
//  4. otherwise the two times: behind only when the checkout's is strictly earlier. A launcher from
//     before the times were recorded dated its commit at the move, never earlier than the tree it
//     moved to, so this can mistake an old checkout for a new one only when its move happened after
//     the release's commit was made, and never the other way round — the direction in which a
//     mistake would move newer code and a migrated database back.
func decidePosition(release, checkout codeMark, found bool, history map[string]bool) codePosition {
	if release.Commit == "" || !found {
		return positionUnknown
	}
	if checkout.Commit != "" && sameCommit(checkout.Commit, release.Commit) {
		return positionLevel
	}
	if checkout.Commit != "" && history != nil {
		for commit := range history {
			if sameCommit(checkout.Commit, commit) {
				return positionBehind
			}
		}
		return positionAhead
	}
	if release.At.IsZero() || checkout.At.IsZero() {
		return positionUnknown
	}
	if checkout.At.Before(release.At) {
		return positionBehind
	}
	return positionAhead
}

// sameCommit compares two spellings of a commit, either of which may be abbreviated.
func sameCommit(a, b string) bool {
	a, b = strings.ToLower(a), strings.ToLower(b)
	if len(a) > len(b) {
		a, b = b, a
	}
	return len(a) >= 7 && strings.HasPrefix(b, a)
}

// releaseCode is the release's own code as the seed carries it, read and checked once per launcher:
// the archive is needed for a move, the mark and the history for every start's decision.
type releaseCode struct {
	mark    codeMark
	history map[string]bool
	archive []byte
}

// releaseCodeOf reads the seed's code for one checkout. ok is false when the seed carries none for
// this remote, or what it carries does not check out — which is said in the log, and means the
// installation has nothing to be brought up to.
func releaseCodeOf(seed *Seed, name, remote string, log func(string, ...any)) (releaseCode, bool) {
	carried, ok := seed.repo(name, remote)
	if !ok {
		return releaseCode{}, false
	}
	archive, err := seed.read(carried, name, nil)
	if err != nil {
		log("the installation's copy of %s is not usable (%v); the checkout is not compared with it", name, err)
		return releaseCode{}, false
	}
	inside, at := archiveMark(archive)
	if inside != "" && !sameCommit(inside, carried.Commit) {
		log("the installation's copy of %s is of commit %s, not the %s its manifest names; the checkout is not compared with it", name, shortCommit(inside), shortCommit(carried.Commit))
		return releaseCode{}, false
	}
	history, err := seed.history(carried)
	if err != nil {
		log("the installation's list of the commits %s was built on is not usable (%v); the checkout is compared by date", name, err)
		history = nil
	}
	return releaseCode{mark: codeMark{Commit: carried.Commit, At: at}, history: history, archive: archive}, true
}

// releaseCode is this launcher's release code, read on first use.
func (n *Native) releaseCode() (releaseCode, bool) {
	if !n.releaseRead {
		n.release, n.releaseOK = releaseCodeOf(n.openSeed(), "daedalus", botRemote(), n.log)
		n.releaseRead = true
	}
	return n.release, n.releaseOK
}

// position is where the checkout stands against this launcher's release, with what was compared.
func (n *Native) position(ctx context.Context) (codePosition, codeMark, codeMark) {
	release, ok := n.releaseCode()
	if !ok || !exists(n.paths.Bot) {
		return positionUnknown, release.mark, codeMark{}
	}
	checkout, found, err := checkoutMark(ctx, n.gitRunner(), "daedalus")
	if err != nil {
		n.log("where the checkout stands cannot be read (%v)", err)
		return positionUnknown, release.mark, codeMark{}
	}
	return decidePosition(release.mark, checkout, found, release.history), release.mark, checkout
}

// handBundle decides whether the supervisor is given the app build this launcher carries, which it
// puts in place of the checkout's whenever the two differ. The build is the release's: given to a
// checkout behind the release, it is exactly the new app over the old host. Level or ahead, it is
// no newer than the host. With nothing to compare by, it goes only to a checkout with no build at
// all — a first run, or a build someone deleted — where the alternative is no app.
func handBundle(position codePosition, checkoutHasBuild bool) bool {
	switch position {
	case positionLevel, positionAhead:
		return true
	case positionBehind:
		return false
	}
	return !checkoutHasBuild
}

// appBundleEnv is DAEDALUS_BAKED_APP for the supervisor, or nothing (handBundle).
func (n *Native) appBundleEnv(ctx context.Context) []string {
	bundle := bundledApp()
	if bundle == "" {
		return nil
	}
	position, release, checkout := n.position(ctx)
	// A checkout moved past the release to main has the app an update built from that main
	// (appbuild.go). The release's build is older than both, and handing it over would put the old
	// app over the newer host — the mismatch this whole decision exists to prevent, from the other side.
	if position == positionAhead && ownAppBuild(n.paths.Bot, checkout) {
		n.log("the checkout is at %s, past this installation's release %s, and keeps the app built from it", checkout.describe(), release.describe())
		return nil
	}
	if !handBundle(position, exists(filepath.Join(n.paths.Bot, "miniapp", "dist", "index.html"))) {
		n.log("the app this installation carries is not put in place: it is %s's, and the checkout is at %s, older than that; the checkout keeps its own app until its code is moved too", release.describe(), checkout.describe())
		return nil
	}
	return []string{"DAEDALUS_BAKED_APP=" + bundle}
}

// catchUpRecord is a catch-up that failed, kept beside the runtime rather than in the data folder,
// which a rollback restores to the state from before the attempt. While it names this launcher's
// release, a start does not try again: each attempt writes a backup of the whole data folder first,
// and a failure that repeats on every start would fill the disk with them.
type catchUpRecord struct {
	Release string    `json:"release"`
	At      time.Time `json:"at"`
	Error   string    `json:"error"`
}

func catchUpRecordPath(p Paths) string { return p.stamp("catch-up.json") }

func readCatchUpRecord(p Paths) (catchUpRecord, bool) {
	body, err := os.ReadFile(catchUpRecordPath(p))
	if err != nil {
		return catchUpRecord{}, false
	}
	var record catchUpRecord
	if json.Unmarshal(body, &record) != nil {
		return catchUpRecord{}, false
	}
	return record, true
}

func writeCatchUpRecord(p Paths, record catchUpRecord) {
	if err := os.MkdirAll(p.RuntimeStamps, 0o755); err != nil {
		return
	}
	body, _ := json.MarshalIndent(record, "", "  ")
	_ = os.WriteFile(catchUpRecordPath(p), append(body, '\n'), 0o644)
}

// errCatchUpHeld is a catch-up not attempted because the last attempt at the same release failed.
var errCatchUpHeld = errors.New("held back")

// catchUp brings a native installation's checkout, environment and app to the release the launcher
// came with, when the checkout is behind it. moved reports that it did, in which case the stack is
// already up on the release — the move's own start brought it up and checked it. An error is a
// catch-up that was needed and did not happen; the installation is then as it was before it, and
// the caller starts it that way.
func (a *App) catchUp(ctx context.Context) (moved bool, err error) {
	if !a.Native() || a.moving || !exists(a.paths.Bot) {
		return false, nil
	}
	if _, ok := a.native.openSeed().repo("daedalus", botRemote()); !ok {
		return false, nil
	}
	// git reads the checkout's history, and the move needs uv and the interpreter; all three come
	// from the seed when the runtime does not have them yet.
	if err := catchUpTools(ctx, a.native); err != nil {
		return false, err
	}
	position, release, checkout := a.native.position(ctx)
	if position != positionBehind {
		return false, nil
	}
	if record, ok := readCatchUpRecord(a.paths); ok && sameCommit(record.Release, release.Commit) {
		return false, fmt.Errorf("%w: the move to the release %s was tried on %s and failed (%s); remove %s to try it again on the next start, or press Update",
			errCatchUpHeld, shortCommit(release.Commit), record.At.Local().Format("2006-01-02 15:04"), record.Error, catchUpRecordPath(a.paths))
	}
	code, _ := a.native.releaseCode()
	a.log("the checkout is at %s, older than this installation's release %s: bringing the code, its environment and the app to the release together, with the data protected first", checkout.describe(), release.describe())
	err = a.moveToRelease(ctx, code)
	if err != nil {
		writeCatchUpRecord(a.paths, catchUpRecord{Release: release.Commit, At: time.Now().UTC(), Error: err.Error()})
		return false, err
	}
	_ = os.Remove(catchUpRecordPath(a.paths))
	a.log("the code, the environment and the app are at the release %s", release.describe())
	return true, nil
}

// releaseWhat is how the commit of a catch-up's move names the tree, as a first run from the seed
// names it (ensureReposFrom).
const releaseWhat = "the release's daedalus"

// catchUpTools and catchUpStack are what a catch-up runs with: the runtime's tools, and the stack
// the update moves and checks. The tests put a stack in that moves the checkout without starting
// anything, and tools that are already there.
var (
	catchUpTools = func(ctx context.Context, n *Native) error { return n.EnsureTools(ctx) }
	catchUpStack = func(a *App, code map[string][]byte) upgradeStack {
		return appStack{app: a, code: code, what: releaseWhat}
	}
)

// moveToRelease is the update (update.go) with the release's own code in place of a download.
func (a *App) moveToRelease(ctx context.Context, code releaseCode) error {
	stack := catchUpStack(a, map[string][]byte{"daedalus": code.archive})
	u := &Upgrader{paths: a.paths, stack: stack, mode: a.Mode(), out: &logWriter{log: a.log}, opts: upgradeOptions{yes: true}}
	if a.lock != nil {
		u.lock, u.inLauncher = a.lock, true
	}
	return u.update(ctx)
}

// history is the list of commits a checkout's code in the seed was built on, when the seed carries
// one: one commit per line, checked against its manifest entry. A seed without it answers nil.
func (s *Seed) history(f seedFile) (map[string]bool, error) {
	if s == nil || f.History == nil || f.History.File == "" {
		return nil, nil
	}
	target, err := s.path(f.History.File)
	if err != nil {
		return nil, err
	}
	body, err := readSeedFile(target, "history", nil)
	if err != nil {
		return nil, err
	}
	sum := sha256.Sum256(body)
	if got := hex.EncodeToString(sum[:]); got != f.History.SHA256 {
		return nil, fmt.Errorf("%s is not what the release recorded", f.History.File)
	}
	commits := map[string]bool{}
	scanner := bufio.NewScanner(bytes.NewReader(body))
	for scanner.Scan() {
		if commit := strings.ToLower(strings.TrimSpace(scanner.Text())); commit != "" {
			commits[commit] = true
		}
	}
	return commits, scanner.Err()
}
