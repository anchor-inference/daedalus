package main

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

const (
	oldCommit     = "1111111111111111111111111111111111111111"
	releaseCommit = "2222222222222222222222222222222222222222"
	laterCommit   = "3333333333333333333333333333333333333333"
)

var (
	oldTime     = time.Date(2026, 11, 13, 10, 0, 0, 0, time.UTC)
	releaseTime = time.Date(2026, 12, 5, 20, 0, 0, 0, time.UTC)
	laterTime   = time.Date(2026, 12, 9, 8, 0, 0, 0, time.UTC)
)

// gitArchive is an archive the way git archive makes one, and so codeload and the seed: the commit in
// a pax global header, every entry dated at the commit, everything under one wrapping folder.
func gitArchive(t *testing.T, commit string, at time.Time, files map[string]string) []byte {
	t.Helper()
	var buf bytes.Buffer
	zipped := gzip.NewWriter(&buf)
	archive := tar.NewWriter(zipped)
	if commit != "" {
		if err := archive.WriteHeader(&tar.Header{Typeflag: tar.TypeXGlobalHeader, Name: "pax_global_header", PAXRecords: map[string]string{"comment": commit}, Format: tar.FormatPAX}); err != nil {
			t.Fatal(err)
		}
	}
	root := "daedalus-" + commit
	if err := archive.WriteHeader(&tar.Header{Name: root + "/", Typeflag: tar.TypeDir, Mode: 0o755, ModTime: at}); err != nil {
		t.Fatal(err)
	}
	for name, body := range files {
		if err := archive.WriteHeader(&tar.Header{Name: root + "/" + name, Typeflag: tar.TypeReg, Mode: 0o644, Size: int64(len(body)), ModTime: at}); err != nil {
			t.Fatal(err)
		}
		if _, err := archive.Write([]byte(body)); err != nil {
			t.Fatal(err)
		}
	}
	if err := archive.Close(); err != nil {
		t.Fatal(err)
	}
	if err := zipped.Close(); err != nil {
		t.Fatal(err)
	}
	return buf.Bytes()
}

// writeSeed puts a seed holding one code archive into a folder of its own; history, when given, is
// listed beside it as a release made by make-seed lists it.
func writeSeed(t *testing.T, archive []byte, commit string, history []string) *Seed {
	t.Helper()
	dir := t.TempDir()
	if err := os.MkdirAll(filepath.Join(dir, "code"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "code", "daedalus.tar.gz"), archive, 0o644); err != nil {
		t.Fatal(err)
	}
	entry := seedEntry("code/daedalus.tar.gz", archive)
	entry.Remote, entry.Commit = defaultBotRemote, commit
	if history != nil {
		listed := []byte(strings.Join(history, "\n") + "\n")
		if err := os.WriteFile(filepath.Join(dir, "code", "daedalus.history"), listed, 0o644); err != nil {
			t.Fatal(err)
		}
		h := seedEntry("code/daedalus.history", listed)
		entry.History = &h
	}
	body, err := json.Marshal(seedManifest{Format: seedFormat, Repos: map[string]seedFile{"daedalus": entry}, Wheels: map[string]seedFile{}})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "manifest.json"), body, 0o644); err != nil {
		t.Fatal(err)
	}
	seed := openSeedAt(dir, platformKey(runtime.GOOS, runtime.GOARCH), t.Logf)
	if seed == nil {
		t.Fatal("the seed did not open")
	}
	return seed
}

func needGit(t *testing.T) {
	t.Helper()
	if _, err := exec.LookPath("git"); err != nil {
		t.Skip("no git here")
	}
	// The machine's own git configuration — a signing key, a hook — is not the installation's.
	t.Setenv("GIT_CONFIG_GLOBAL", os.DevNull)
	t.Setenv("GIT_CONFIG_NOSYSTEM", "1")
	t.Setenv("DAEDALUS_GIT_REMOTE", "")
}

// rig is a native installation whose checkout an earlier launcher made: a first run, then an update
// whose commit says only "the published main" and is dated at the move, as every launcher before
// this one wrote it. The database is at the old schema.
type rig struct {
	app   *App
	paths Paths
	git   gitRunner
}

func newRig(t *testing.T, seed *Seed) *rig {
	t.Helper()
	needGit(t)
	paths, err := NewPaths(filepath.Join(t.TempDir(), "data"))
	if err != nil {
		t.Fatal(err)
	}
	if err := paths.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	for name, body := range map[string]string{
		"state/daedalus.sqlite": "schema 160\n",
		"mode":                  "native\n",
	} {
		full := filepath.Join(paths.Data, filepath.FromSlash(name))
		os.MkdirAll(filepath.Dir(full), 0o755)
		if err := os.WriteFile(full, []byte(body), 0o640); err != nil {
			t.Fatal(err)
		}
	}
	app := NewApp(paths)
	app.SetMode(ModeNative)
	app.native.seed, app.native.seedOpened = seed, true
	r := &rig{app: app, paths: paths, git: app.native.gitRunner()}
	ctx := context.Background()
	old := gitArchive(t, oldCommit, oldTime, map[string]string{
		"pyproject.toml":         "protocore = { path = \"../protocore-exp\", editable = true }\n",
		"launcher/supervisor.py": "the old supervisor\n",
		"gone-upstream.py":       "dropped by the release\n",
		"miniapp/package.json":   "{}\n",
	})
	if err := unpackTarball(old, paths.Bot); err != nil {
		t.Fatal(err)
	}
	if _, err := r.git(ctx, "daedalus", "init", "-q", "-b", branch); err != nil {
		t.Fatal(err)
	}
	if err := commitAll(ctx, r.git, "daedalus", "the published main"); err != nil {
		t.Fatal(err)
	}
	// The old app build, untracked, as the checkout's own.
	r.write(t, "daedalus/miniapp/dist/index.html", "the old app\n")
	r.write(t, "daedalus/.gitignore", "miniapp/dist/\n")
	if err := commitAll(ctx, r.git, "daedalus", "the published main"); err != nil {
		t.Fatal(err)
	}
	// A legacy launcher dated its commit at the move: well before the release here.
	if _, err := r.git(ctx, "daedalus", "-c", "user.name=daedalus-desktop", "-c", "user.email="+launcherAuthor,
		"commit", "-q", "--amend", "--no-edit", "--date="+oldTime.Add(time.Hour).Format(time.RFC3339)); err != nil {
		t.Fatal(err)
	}
	real := catchUpTools
	catchUpTools = func(context.Context, *Native) error { return nil }
	t.Cleanup(func() { catchUpTools = real })
	return r
}

func (r *rig) write(t *testing.T, name, body string) {
	t.Helper()
	full := filepath.Join(r.paths.Data, filepath.FromSlash(name))
	os.MkdirAll(filepath.Dir(full), 0o755)
	if err := os.WriteFile(full, []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
}

func (r *rig) read(name string) string {
	body, err := os.ReadFile(filepath.Join(r.paths.Data, filepath.FromSlash(name)))
	if err != nil {
		return "<missing>"
	}
	return string(body)
}

func (r *rig) head(t *testing.T) string {
	t.Helper()
	out, err := r.git(context.Background(), "daedalus", "rev-parse", "HEAD")
	if err != nil {
		t.Fatal(err)
	}
	return strings.TrimSpace(out)
}

// movingStack is the stack a catch-up moves: the real move of the checkout, the real backup around
// it, and in place of starting the agent, a migration of the database — then the health check's
// answer, which a test can make a failure.
type movingStack struct {
	r       *rig
	code    map[string][]byte
	what    string
	fail    bool
	updates int
}

func (s *movingStack) Configured() bool                                  { return true }
func (s *movingStack) Stop(context.Context) error                        { return nil }
func (s *movingStack) Leave(context.Context)                             {}
func (s *movingStack) Snapshot(context.Context, string, *Manifest) error { return nil }
func (s *movingStack) Restore(context.Context, string, *Manifest) error  { return nil }
func (s *movingStack) Prepare(context.Context) error                     { return nil }

func (s *movingStack) UpdateAndCheck(ctx context.Context) error {
	s.updates++
	if err := ApplyRepos(ctx, s.r.paths, s.r.git, func(string, ...any) {}, s.code, s.what); err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(s.r.paths.State, "daedalus.sqlite"), []byte("schema 188\n"), 0o640); err != nil {
		return err
	}
	// What the new supervisor does with the bundle the launcher now hands it.
	if err := os.WriteFile(filepath.Join(s.r.paths.Bot, "miniapp", "dist", "index.html"), []byte("the release's app\n"), 0o644); err != nil {
		return err
	}
	if s.fail {
		return errors.New("the app did not answer on this start's boot id")
	}
	return nil
}

func (r *rig) stack(t *testing.T, fail bool) *movingStack {
	t.Helper()
	moving := &movingStack{r: r, fail: fail}
	real := catchUpStack
	catchUpStack = func(a *App, code map[string][]byte) upgradeStack {
		moving.code, moving.what = code, releaseWhat
		return moving
	}
	t.Cleanup(func() { catchUpStack = real })
	return moving
}

func releaseSeed(t *testing.T, history []string) (*Seed, map[string]string) {
	t.Helper()
	files := map[string]string{
		"pyproject.toml":         "protocore-rust = 2.0.0b9\n",
		"launcher/supervisor.py": "the release's supervisor\n",
		"miniapp/package.json":   "{}\n",
		".gitignore":             "miniapp/dist/\n",
	}
	return writeSeed(t, gitArchive(t, releaseCommit, releaseTime, files), releaseCommit, history), files
}

// The rule itself, case by case.
func TestWhereACheckoutStandsAgainstTheRelease(t *testing.T) {
	release := codeMark{Commit: releaseCommit, At: releaseTime}
	history := map[string]bool{releaseCommit: true, oldCommit: true}
	for _, c := range []struct {
		name     string
		release  codeMark
		checkout codeMark
		found    bool
		history  map[string]bool
		want     codePosition
	}{
		{"brought to the release's own commit", release, codeMark{Commit: releaseCommit, At: releaseTime}, true, history, positionLevel},
		{"the release's commit, abbreviated", release, codeMark{Commit: releaseCommit[:12]}, true, nil, positionLevel},
		{"a commit the release was built on", release, codeMark{Commit: oldCommit, At: oldTime}, true, history, positionBehind},
		{"a commit the release does not know (a later main)", release, codeMark{Commit: laterCommit, At: laterTime}, true, history, positionAhead},
		{"a later commit dated before the release is still not moved back", release, codeMark{Commit: laterCommit, At: oldTime}, true, history, positionAhead},
		{"no history: an older commit by its date", release, codeMark{Commit: oldCommit, At: oldTime}, true, nil, positionBehind},
		{"no history: a newer commit by its date", release, codeMark{Commit: laterCommit, At: laterTime}, true, nil, positionAhead},
		{"an earlier launcher's move, dated before the release", release, codeMark{At: oldTime}, true, history, positionBehind},
		{"an earlier launcher's move, dated after the release", release, codeMark{At: laterTime}, true, history, positionAhead},
		{"no launcher ever moved the checkout", release, codeMark{}, false, history, positionUnknown},
		{"no release to compare with", codeMark{}, codeMark{Commit: oldCommit, At: oldTime}, true, history, positionUnknown},
		{"no date on either side and no commit to look up", codeMark{Commit: releaseCommit}, codeMark{At: oldTime}, true, nil, positionUnknown},
	} {
		if got := decidePosition(c.release, c.checkout, c.found, c.history); got != c.want {
			t.Errorf("%s: %s, want %s", c.name, got, c.want)
		}
	}
}

// The release's app goes only where it cannot be newer than the host.
func TestTheReleasesAppIsNeverPutOverAnOlderHost(t *testing.T) {
	for _, c := range []struct {
		position codePosition
		build    bool
		want     bool
	}{
		{positionLevel, true, true},
		{positionAhead, true, true},
		{positionBehind, true, false},
		{positionBehind, false, false},
		{positionUnknown, true, false},
		{positionUnknown, false, true},
	} {
		if got := handBundle(c.position, c.build); got != c.want {
			t.Errorf("%s, checkout build %v: handed %v, want %v", c.position, c.build, got, c.want)
		}
	}
}

// What git archive writes is what a move records: the commit and its time.
func TestAnArchiveSaysWhichCommitItIs(t *testing.T) {
	commit, at := archiveMark(gitArchive(t, releaseCommit, releaseTime, map[string]string{"a": "b"}))
	if commit != releaseCommit || !at.Equal(releaseTime) {
		t.Fatalf("got %s at %s", commit, at)
	}
	commit, at = archiveMark(tarGz(t, "daedalus-x", map[string]string{"a": "b"}))
	if commit != "" || !at.IsZero() {
		t.Fatalf("an archive with neither said %s at %s", commit, at)
	}
}

// A move records where it brought the checkout, and the next launcher reads it back — through the
// agent's own commits on top, which are not the launcher's.
func TestAMoveIsReadBackThroughTheAgentsCommits(t *testing.T) {
	seed, _ := releaseSeed(t, nil)
	r := newRig(t, seed)
	ctx := context.Background()
	mark, found, err := checkoutMark(ctx, r.git, "daedalus")
	if err != nil || !found || mark.Commit != "" || !mark.At.Equal(oldTime.Add(time.Hour)) {
		t.Fatalf("the earlier launcher's move read as %+v found=%v err=%v", mark, found, err)
	}
	archive := gitArchive(t, laterCommit, laterTime, map[string]string{"pyproject.toml": "later\n"})
	if err := ApplyRepos(ctx, r.paths, r.git, t.Logf, map[string][]byte{"daedalus": archive}, ""); err != nil {
		t.Fatal(err)
	}
	r.write(t, "daedalus/agent.py", "the agent's own work\n")
	if _, err := r.git(ctx, "daedalus", "add", "-A"); err != nil {
		t.Fatal(err)
	}
	if _, err := r.git(ctx, "daedalus", "-c", "user.name=Daedalus", "-c", "user.email=daedalus@localhost", "commit", "-q", "-m", "the agent's change"); err != nil {
		t.Fatal(err)
	}
	mark, found, err = checkoutMark(ctx, r.git, "daedalus")
	if err != nil || !found || mark.Commit != laterCommit || !mark.At.Equal(laterTime) {
		t.Fatalf("the move read back as %+v found=%v err=%v", mark, found, err)
	}
}

// The case the operator met: an installer over an installation weeks older. The first start moves
// the checkout to the release, keeps the agent's uncommitted edit as a commit of its own, drops what
// the release dropped, migrates under a verified backup, and from then on hands the release's app.
func TestAnInstallerOverAnOlderInstallationBringsTheCheckoutToTheRelease(t *testing.T) {
	seed, files := releaseSeed(t, []string{releaseCommit, oldCommit})
	r := newRig(t, seed)
	stack := r.stack(t, false)
	before := r.head(t)
	r.write(t, "daedalus/launcher/supervisor.py", "the old supervisor, edited by the agent\n")
	if position, _, _ := r.app.native.position(context.Background()); position != positionBehind {
		t.Fatalf("an installation weeks older than the release reads as %s", position)
	}
	moved, err := r.app.catchUp(context.Background())
	if err != nil || !moved {
		t.Fatalf("moved=%v err=%v", moved, err)
	}
	for name, body := range files {
		if got := r.read("daedalus/" + name); got != body {
			t.Fatalf("%s is %q, not the release's", name, got)
		}
	}
	if r.read("daedalus/gone-upstream.py") != "<missing>" {
		t.Fatal("a file the release dropped survived the move")
	}
	if r.read("state/daedalus.sqlite") != "schema 188\n" || r.read("daedalus/miniapp/dist/index.html") != "the release's app\n" {
		t.Fatal("the database or the app did not move with the code")
	}
	log, err := r.git(context.Background(), "daedalus", "log", "--format=%s", before+"..HEAD")
	if err != nil {
		t.Fatal(err)
	}
	if want := "the release's daedalus at " + releaseCommit + "\nthe work in progress the checkout held before it was moved"; strings.TrimSpace(log) != want {
		t.Fatalf("the history on top of the old checkout is\n%s", log)
	}
	edited, err := r.git(context.Background(), "daedalus", "show", "HEAD~1:launcher/supervisor.py")
	if err != nil || edited != "the old supervisor, edited by the agent\n" {
		t.Fatalf("the agent's edit is not in the history: %q %v", edited, err)
	}
	journal, err := readJournal(r.paths)
	if err != nil || journal.Kind != kindUpdate || journal.Stage != stageCommitted {
		t.Fatalf("journal %+v %v", journal, err)
	}
	if _, err := VerifyBackup(journal.Backup); err != nil {
		t.Fatalf("the move was not protected by a verified backup: %v", err)
	}
	if position, _, _ := r.app.native.position(context.Background()); position != positionLevel {
		t.Fatalf("after the move the checkout reads as %s", position)
	}
	// The next start finds nothing to do.
	if moved, err := r.app.catchUp(context.Background()); moved || err != nil || stack.updates != 1 {
		t.Fatalf("a second start moved again: moved=%v err=%v updates=%d", moved, err, stack.updates)
	}
}

// When the release's commit list is missing, the dates decide, and an earlier launcher's date is
// the move's: still older than the release here.
func TestWithoutAHistoryTheDatesDecide(t *testing.T) {
	seed, _ := releaseSeed(t, nil)
	r := newRig(t, seed)
	r.stack(t, false)
	if moved, err := r.app.catchUp(context.Background()); err != nil || !moved {
		t.Fatalf("moved=%v err=%v", moved, err)
	}
}

// A checkout level with the release, or ahead of it, is not touched: not moved back, not backed up.
func TestALevelOrNewerCheckoutIsLeftAsItIs(t *testing.T) {
	for _, c := range []struct {
		name   string
		commit string
		at     time.Time
	}{
		{"level", releaseCommit, releaseTime},
		{"moved on by a later update", laterCommit, laterTime},
	} {
		seed, _ := releaseSeed(t, []string{releaseCommit, oldCommit})
		r := newRig(t, seed)
		stack := r.stack(t, false)
		archive := gitArchive(t, c.commit, c.at, map[string]string{"pyproject.toml": c.name + "\n"})
		if err := ApplyRepos(context.Background(), r.paths, r.git, t.Logf, map[string][]byte{"daedalus": archive}, ""); err != nil {
			t.Fatal(err)
		}
		head := r.head(t)
		moved, err := r.app.catchUp(context.Background())
		if moved || err != nil || stack.updates != 0 || r.head(t) != head || exists(backupsDir(r.paths)) {
			t.Fatalf("%s: moved=%v err=%v updates=%d", c.name, moved, err, stack.updates)
		}
		if position, _, _ := r.app.native.position(context.Background()); !handBundle(position, true) {
			t.Fatalf("%s: the release's app is withheld from a checkout that reads as %s", c.name, position)
		}
	}
}

// A launcher with no seed has nothing to bring the checkout to, and does not try.
func TestWithoutASeedNothingIsMoved(t *testing.T) {
	r := newRig(t, nil)
	stack := r.stack(t, false)
	if moved, err := r.app.catchUp(context.Background()); moved || err != nil || stack.updates != 0 {
		t.Fatalf("moved=%v err=%v updates=%d", moved, err, stack.updates)
	}
	if position, _, _ := r.app.native.position(context.Background()); position != positionUnknown || handBundle(position, true) {
		t.Fatalf("without a seed the checkout reads as %s", position)
	}
}

// A move that does not come up puts everything back — the checkout's tree and history, the database
// and the old app with them — and the release's app stays withheld, so the installation starts as it
// was rather than mixed. The next start does not try again on its own: it says why instead.
func TestAMoveThatFailsLeavesTheInstallationAsItWas(t *testing.T) {
	seed, _ := releaseSeed(t, []string{releaseCommit, oldCommit})
	r := newRig(t, seed)
	stack := r.stack(t, true)
	head := r.head(t)
	moved, err := r.app.catchUp(context.Background())
	if moved || err == nil || !strings.Contains(err.Error(), "boot id") {
		t.Fatalf("moved=%v err=%v", moved, err)
	}
	if r.head(t) != head || r.read("daedalus/launcher/supervisor.py") != "the old supervisor\n" || r.read("daedalus/gone-upstream.py") != "dropped by the release\n" {
		t.Fatal("the checkout was not put back")
	}
	if r.read("state/daedalus.sqlite") != "schema 160\n" || r.read("daedalus/miniapp/dist/index.html") != "the old app\n" {
		t.Fatal("the database or the old app was not put back")
	}
	if journal, _ := readJournal(r.paths); journal.Stage != stageRolledBack {
		t.Fatalf("journal %+v", journal)
	}
	if err := InterruptedUpgrade(r.paths); err != nil {
		t.Fatalf("a rolled-back catch-up blocks the start: %v", err)
	}
	if position, _, _ := r.app.native.position(context.Background()); position != positionBehind || handBundle(position, true) {
		t.Fatalf("after the rollback the checkout reads as %s, and the release's app would be handed", position)
	}
	moved, err = r.app.catchUp(context.Background())
	if moved || !errors.Is(err, errCatchUpHeld) || stack.updates != 1 {
		t.Fatalf("the second start: moved=%v err=%v updates=%d", moved, err, stack.updates)
	}
	if !strings.Contains(err.Error(), catchUpRecordPath(r.paths)) {
		t.Fatalf("the refusal does not say how to try again: %v", err)
	}
}

// A refusal before anything changed — here, a backup that cannot be verified — changes nothing.
func TestAMoveRefusedBeforeItBeginsChangesNothing(t *testing.T) {
	seed, _ := releaseSeed(t, []string{releaseCommit, oldCommit})
	r := newRig(t, seed)
	stack := r.stack(t, false)
	head := r.head(t)
	if runtime.GOOS == "windows" || os.Getuid() == 0 {
		t.Skip("an unwritable folder is not one here")
	}
	os.MkdirAll(backupsDir(r.paths), 0o500)
	t.Cleanup(func() { os.Chmod(backupsDir(r.paths), 0o700) })
	moved, err := r.app.catchUp(context.Background())
	if moved || err == nil || !strings.Contains(err.Error(), "nothing was changed") || stack.updates != 0 {
		t.Fatalf("moved=%v err=%v updates=%d", moved, err, stack.updates)
	}
	if r.head(t) != head || r.read("state/daedalus.sqlite") != "schema 160\n" {
		t.Fatal("a refused move changed the installation")
	}
}

// A history file that is not the one the release recorded is not trusted.
func TestADamagedHistoryIsNotRead(t *testing.T) {
	seed, _ := releaseSeed(t, []string{releaseCommit, oldCommit})
	if err := os.WriteFile(filepath.Join(seed.dir, "code", "daedalus.history"), []byte(laterCommit+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	carried, _ := seed.repo("daedalus", defaultBotRemote)
	if _, err := seed.history(carried); err == nil {
		t.Fatal("a history that does not match the manifest was read")
	}
}

// make-seed writes the history only for the release's own commit.
func TestTheSeedsHistoryStartsAtTheReleasesCommit(t *testing.T) {
	dir := t.TempDir()
	m := &seedMaker{out: dir, manifest: seedManifest{Repos: map[string]seedFile{"daedalus": {File: "code/daedalus.tar.gz"}}}, log: t.Logf}
	list := filepath.Join(dir, "list")
	os.WriteFile(list, []byte(oldCommit+"\n"+releaseCommit+"\n"), 0o644)
	if err := m.history("daedalus", list, releaseCommit); err == nil {
		t.Fatal("a history of another commit was accepted")
	}
	os.WriteFile(list, []byte(releaseCommit+"\n"+oldCommit+"\n"), 0o644)
	if err := m.history("daedalus", list, releaseCommit); err != nil {
		t.Fatal(err)
	}
	if h := m.manifest.Repos["daedalus"].History; h == nil || h.File != "code/daedalus.history" {
		t.Fatalf("the manifest does not list the history: %+v", h)
	}
}
