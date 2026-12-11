package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"
)

// An installation that never chose is on Stable, and so is one whose file says something else: a
// choice that cannot be read must not put it on unreleased code.
func TestTheChannelIsStableUntilTheOperatorChoosesBeta(t *testing.T) {
	paths := setupTempInstall(t)
	if got := StoredChannel(paths); got != ChannelStable {
		t.Fatalf("a fresh installation is on %q, want stable", got)
	}
	if err := os.WriteFile(paths.Channel, []byte("nightly\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if got := StoredChannel(paths); got != ChannelStable {
		t.Fatalf("an unreadable choice reads as %q, want stable", got)
	}
	if err := StoreChannel(paths, ChannelBeta); err != nil {
		t.Fatal(err)
	}
	if got := StoredChannel(paths); got != ChannelBeta {
		t.Fatalf("the stored choice reads as %q, want beta", got)
	}
	if _, ok := ParseChannel("canary"); ok {
		t.Fatal("a channel that does not exist was accepted")
	}
}

// mainListing is GitHub's answer for main's newest commits, newest first.
func mainListing(entries ...mainCommit) []mainCommit { return entries }

func commitOf(sha, message string, at time.Time, parents int) mainCommit {
	var c mainCommit
	c.SHA = sha
	c.Commit.Message = message
	c.Commit.Committer.Date = at
	for i := 0; i < parents; i++ {
		c.Parents = append(c.Parents, struct {
			SHA string `json:"sha"`
		}{SHA: "p"})
	}
	return c
}

const mergeCommit = "4444444444444444444444444444444444444444"

func TestMainIsOfferedOnlyWhenTheCheckoutWasNeverMovedToIt(t *testing.T) {
	listing := mainListing(
		commitOf(laterCommit, "Let the operator choose the update channel\n\nThe body is not the subject.", laterTime, 1),
		commitOf(mergeCommit, "Merge branch 'channel'", laterTime.Add(-time.Hour), 2),
		commitOf(releaseCommit, "Describe the release", releaseTime, 1),
		commitOf(oldCommit, "Something older", oldTime, 1),
	)
	repo := "owner/repo"

	if offer := codeOfferFor(codeMark{Commit: laterCommit[:12], At: laterTime}, true, listing, repo); offer != nil {
		t.Fatalf("a checkout at main's head was offered %+v", offer)
	}

	offer := codeOfferFor(codeMark{Commit: releaseCommit, At: releaseTime}, true, listing, repo)
	if offer == nil || offer.Commit != laterCommit || offer.Short != laterCommit[:7] || offer.Subject != "Let the operator choose the update channel" {
		t.Fatalf("a checkout at the release was offered %+v", offer)
	}
	// The merge's subject names a branch, not a change, and the checkout's own commit is not new.
	if len(offer.Commits) != 1 || offer.Commits[0].Commit != laterCommit || offer.More {
		t.Fatalf("what the update brings reads %+v (more %v)", offer.Commits, offer.More)
	}
	if offer.URL != "https://github.com/owner/repo/compare/"+releaseCommit+"..."+laterCommit || offer.At != laterTime.Format(time.RFC3339) {
		t.Fatalf("the offer links %q at %q", offer.URL, offer.At)
	}

	// Further behind than the listing reaches: still behind, with the list marked as cut short.
	far := codeOfferFor(codeMark{Commit: "5555555555555555555555555555555555555555", At: oldTime.Add(-time.Hour)}, true, listing, repo)
	if far == nil || !far.More || len(far.Commits) != 3 || !strings.Contains(far.URL, "/commit/"+laterCommit) {
		t.Fatalf("a checkout older than the listing was offered %+v", far)
	}
	// A commit main does not have and that is newer than main's head is not something main improves on.
	if ahead := codeOfferFor(codeMark{Commit: "6666666666666666666666666666666666666666", At: laterTime.Add(time.Hour)}, true, listing, repo); ahead != nil {
		t.Fatalf("a checkout newer than main was offered %+v", ahead)
	}
	// No record of any move: Beta is the yes to main, and the update records where it moved.
	if unknown := codeOfferFor(codeMark{}, false, listing, repo); unknown == nil || !unknown.More {
		t.Fatalf("a checkout no launcher ever moved was offered %+v", unknown)
	}
}

// commitsServer answers GitHub's commit listing and counts what it was asked.
func commitsServer(t *testing.T, listing []mainCommit) *[]string {
	t.Helper()
	var mu sync.Mutex
	asked := []string{}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		asked = append(asked, r.URL.Path+"?"+r.URL.RawQuery)
		mu.Unlock()
		if r.URL.Path != "/commits" {
			http.NotFound(w, r)
			return
		}
		_ = json.NewEncoder(w).Encode(listing)
	}))
	t.Cleanup(server.Close)
	t.Setenv("DAEDALUS_RELEASES_API", server.URL)
	return &asked
}

// The operator's switch, end to end inside the launcher: Beta reads where the checkout was moved,
// asks GitHub once and puts main's newer commit in the status; Stable forgets it and moves nothing.
func TestBetaOffersMainAndStableForgetsItWithoutMovingAnything(t *testing.T) {
	seed, _ := releaseSeed(t, []string{releaseCommit, oldCommit})
	r := newRig(t, seed)
	ctx := context.Background()
	release := gitArchive(t, releaseCommit, releaseTime, map[string]string{"pyproject.toml": "the release\n"})
	if err := ApplyRepos(ctx, r.paths, r.git, t.Logf, map[string][]byte{"daedalus": release}, releaseWhat); err != nil {
		t.Fatal(err)
	}
	asked := commitsServer(t, mainListing(
		commitOf(laterCommit, "Let the operator choose the update channel", laterTime, 1),
		commitOf(releaseCommit, "Describe the release", releaseTime, 1),
	))

	if got := r.app.codeStatus(); got.Channel != "stable" || got.Offer != nil || got.Update.State != "idle" {
		t.Fatalf("before any choice the status reads %+v", got)
	}
	if len(*asked) != 0 {
		t.Fatalf("Stable asked GitHub for %v", *asked)
	}
	if err := r.app.SetChannel(ctx, ChannelBeta); err != nil {
		t.Fatal(err)
	}
	code := r.app.codeStatus()
	if code.Channel != "beta" || code.Offer == nil || code.Offer.Commit != laterCommit || code.Error != "" {
		t.Fatalf("on Beta the status reads %+v", code)
	}
	if code.Current == nil || code.Current.Commit != releaseCommit || code.Checked == "" {
		t.Fatalf("on Beta the checkout reads as %+v, checked %q", code.Current, code.Checked)
	}
	if len(*asked) != 1 || !strings.Contains((*asked)[0], "sha=main") {
		t.Fatalf("GitHub was asked %v", *asked)
	}

	head := r.head(t)
	if err := r.app.SetChannel(ctx, ChannelStable); err != nil {
		t.Fatal(err)
	}
	if code := r.app.codeStatus(); code.Channel != "stable" || code.Offer != nil {
		t.Fatalf("back on Stable the status reads %+v", code)
	}
	if r.head(t) != head || len(*asked) != 1 {
		t.Fatalf("going back to Stable moved the checkout or asked GitHub again (%v)", *asked)
	}
}

// After a move to main on Beta and a return to Stable, the checkout is ahead of the release: the
// catch-up leaves it where it is, and the app built from it stays in place of the release's.
func TestACheckoutMovedToMainKeepsItsPlaceAndItsApp(t *testing.T) {
	seed, _ := releaseSeed(t, []string{releaseCommit, oldCommit})
	r := newRig(t, seed)
	stack := r.stack(t, false)
	ctx := context.Background()
	archive := gitArchive(t, laterCommit, laterTime, map[string]string{"pyproject.toml": "main\n", ".gitignore": "miniapp/dist/\n"})
	if err := ApplyRepos(ctx, r.paths, r.git, t.Logf, map[string][]byte{"daedalus": archive}, ""); err != nil {
		t.Fatal(err)
	}
	built := filepath.Join(t.TempDir(), "built")
	r.writeAt(t, filepath.Join(built, "index.html"), "main's app\n")
	r.writeAt(t, filepath.Join(built, builtFromStamp), laterCommit+"\n")
	if err := installBuiltApp(r.paths.Bot, built); err != nil {
		t.Fatal(err)
	}
	if err := StoreChannel(r.paths, ChannelStable); err != nil {
		t.Fatal(err)
	}
	moved, err := r.app.catchUp(ctx)
	if moved || err != nil || stack.updates != 0 {
		t.Fatalf("the catch-up moved a checkout ahead of the release: moved=%v err=%v updates=%d", moved, err, stack.updates)
	}
	position, _, checkout := r.app.native.position(ctx)
	if position != positionAhead || !ownAppBuild(r.paths.Bot, checkout) {
		t.Fatalf("the checkout reads as %s at %+v, its own build %v", position, checkout, ownAppBuild(r.paths.Bot, checkout))
	}
	if got := r.read("daedalus/miniapp/dist/index.html"); got != "main's app\n" {
		t.Fatalf("the app in the checkout is %q", got)
	}
	// A build stamped with another commit is one the code has moved on from.
	if ownAppBuild(r.paths.Bot, codeMark{Commit: releaseCommit}) || ownAppBuild(r.paths.Bot, codeMark{}) {
		t.Fatal("a build was taken as made from a commit its stamp does not name")
	}
}

func (r *rig) writeAt(t *testing.T, full, body string) {
	t.Helper()
	os.MkdirAll(filepath.Dir(full), 0o755)
	if err := os.WriteFile(full, []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
}

// The new build replaces the old one whole — the release's stamp goes with it, or the supervisor
// would take the new build for the release's and keep it, or not, for the wrong reason.
func TestABuiltAppReplacesTheCheckoutsWhole(t *testing.T) {
	bot := filepath.Join(t.TempDir(), "daedalus")
	dist := filepath.Join(bot, "miniapp", "dist")
	for name, body := range map[string]string{"index.html": "the release's app\n", ".daedalus-baked-index": "digest\n", "assets/old.js": "old\n"} {
		os.MkdirAll(filepath.Dir(filepath.Join(dist, name)), 0o755)
		os.WriteFile(filepath.Join(dist, name), []byte(body), 0o644)
	}
	built := t.TempDir()
	os.WriteFile(filepath.Join(built, "index.html"), []byte("main's app\n"), 0o644)
	os.WriteFile(filepath.Join(built, builtFromStamp), []byte(laterCommit+"\n"), 0o644)
	if err := installBuiltApp(bot, built); err != nil {
		t.Fatal(err)
	}
	if body, _ := os.ReadFile(filepath.Join(dist, "index.html")); string(body) != "main's app\n" {
		t.Fatalf("the index is %q", body)
	}
	for _, gone := range []string{filepath.Join(dist, ".daedalus-baked-index"), filepath.Join(dist, "assets", "old.js"), filepath.Join(bot, "miniapp", ".dist-next-launcher"), filepath.Join(bot, "miniapp", ".dist-previous-launcher")} {
		if exists(gone) {
			t.Fatalf("%s is still there", gone)
		}
	}
	if !ownAppBuild(bot, codeMark{Commit: laterCommit}) {
		t.Fatal("the build is not recognised as made from its commit")
	}
}

// The build runs with the runtime's own npm, in the tree the update fetched, and leaves the result
// stamped where the move will find it; a failing npm is a refusal that says what npm said.
func TestTheAppOfMainIsBuiltBeforeTheMove(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("the stand-in npm is a shell script")
	}
	paths := setupTempInstall(t)
	n := NewNative(paths, t.Logf)
	npm := filepath.Join(paths.RuntimeNode, "bin", "npm")
	script := "#!/bin/sh\n" +
		"echo \"$@\" >> \"$NPM_CALLS\"\n" +
		"[ -n \"$NPM_FAIL\" ] && { echo 'npm ERR! the build broke'; exit 1; }\n" +
		"case \"$npm_config_cache\" in */cache/npm) ;; *) echo 'no cache of its own'; exit 1;; esac\n" +
		"[ \"$1\" = run ] && { mkdir -p dist; echo built > dist/index.html; }\n" +
		"exit 0\n"
	os.MkdirAll(filepath.Dir(npm), 0o755)
	if err := os.WriteFile(npm, []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	calls := filepath.Join(t.TempDir(), "calls")
	t.Setenv("NPM_CALLS", calls)
	tree := filepath.Join(paths.Runtime, "staging-test", "daedalus")
	os.MkdirAll(filepath.Join(tree, "miniapp"), 0o755)
	os.WriteFile(filepath.Join(tree, "miniapp", "package.json"), []byte("{}\n"), 0o644)

	built, err := n.buildApp(context.Background(), tree, laterCommit)
	if err != nil {
		t.Fatal(err)
	}
	if built != appNext(paths) || readFile(filepath.Join(built, "index.html")) != "built\n" || strings.TrimSpace(readFile(filepath.Join(built, builtFromStamp))) != laterCommit {
		t.Fatalf("the build is at %q with %q", built, readFile(filepath.Join(built, builtFromStamp)))
	}
	if got := readFile(calls); got != "ci --no-audit --no-fund\nrun build\n" {
		t.Fatalf("npm was run as %q", got)
	}

	t.Setenv("NPM_FAIL", "1")
	if _, err := n.buildApp(context.Background(), tree, laterCommit); err == nil || !strings.Contains(err.Error(), "the build broke") {
		t.Fatalf("a failing build answered %v", err)
	}
	// A tree with no app to build — the tests' fixture trees — is not an error.
	if built, err := n.buildApp(context.Background(), t.TempDir(), laterCommit); built != "" || err != nil {
		t.Fatalf("a tree without an app answered %q, %v", built, err)
	}
}

// The outcome of an update is kept for the app, which the update stops and finds again afterwards.
func TestAnUpdatesOutcomeIsKeptForTheApp(t *testing.T) {
	paths := setupTempInstall(t)
	app := NewApp(paths)
	app.SetMode(ModeDocker)
	id, err := app.StartUpdate()
	if err != nil {
		t.Fatal(err)
	}
	if got := app.codeStatus().Update; got.State != "running" || got.Job != id {
		t.Fatalf("a claimed update reads %+v", got)
	}
	if err := app.RunUpdate(context.Background(), id); err == nil {
		t.Fatal("an update in Docker mode went ahead")
	}
	got := app.codeStatus().Update
	if got.State != "failed" || got.Error != errDockerNotCovered.Error() || got.Job != id || got.At == "" {
		t.Fatalf("the failed update reads %+v", got)
	}
	if job, ok := app.JobStatus(id); !ok || job.State != "failed" {
		t.Fatalf("the job reads %+v", job)
	}
}

// The switch is the app's to reach over the bridge, behind the token, and only in native mode.
func TestTheChannelSwitchIsAnAction(t *testing.T) {
	paths := setupTempInstall(t)
	if err := WriteSetup(paths, Setup{}, ModeNative); err != nil {
		t.Fatal(err)
	}
	docker := NewServer(NewApp(paths), 0)
	if err := docker.Start(); err != nil {
		t.Fatal(err)
	}
	if got := post(t, docker.URL()+"api/action/channel/beta", map[string]string{csrfHeader: docker.csrf}, nil); got != http.StatusNotImplemented {
		t.Fatalf("the switch in an installation that is not native answered %d", got)
	}
	docker.Stop(context.Background())

	if err := StoreMode(paths, ModeNative); err != nil {
		t.Fatal(err)
	}
	t.Setenv("DAEDALUS_RELEASES_API", "http://127.0.0.1:1")
	server := NewServer(NewApp(paths), 0)
	if err := server.Start(); err != nil {
		t.Fatal(err)
	}
	defer server.Stop(context.Background())
	if got := post(t, server.URL()+"api/action/channel/beta", nil, nil); got != http.StatusForbidden {
		t.Fatalf("the switch without the token answered %d", got)
	}
	if got := post(t, server.URL()+"api/action/channel/beta", map[string]string{csrfHeader: server.csrf}, nil); got != http.StatusAccepted {
		t.Fatalf("the switch answered %d", got)
	}
	if StoredChannel(paths) != ChannelBeta {
		t.Fatal("the switch did not record Beta")
	}
	var status struct {
		Code CodeStatus `json:"code"`
	}
	if err := json.Unmarshal([]byte(get(t, http.DefaultClient, server.URL()+"api/status")), &status); err != nil {
		t.Fatal(err)
	}
	if status.Code.Channel != "beta" {
		t.Fatalf("the status says the channel is %q", status.Code.Channel)
	}
}

func TestCodeStepIsRecordedOnlyWhileTheAppsUpdateRuns(t *testing.T) {
	a := &App{}
	a.codeStep("download")
	if a.codeUpdate.Step != "" {
		t.Fatalf("a step outside an update was recorded: %+v", a.codeUpdate)
	}
	a.codeUpdate = CodeUpdate{State: "running", Job: "j"}
	a.codeStep("environment")
	if a.codeUpdate.Step != "environment" || a.codeUpdate.StepAt == "" || a.codeUpdate.Job != "j" {
		t.Fatalf("the running update's step was not recorded: %+v", a.codeUpdate)
	}
}
