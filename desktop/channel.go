package main

// The update channel: which published code a native installation is offered.
//
// Stable is what every installation had before there was a choice: the code moves only with a
// signed launcher release — the catch-up to the release an installer brought (catchup.go), or the
// last step of an upgrade. Beta follows main: the launcher asks GitHub for main's newest commits on
// the release check's own cadence, and when main holds a commit the checkout was never moved to, the
// app offers it, and the operator's yes runs the same update the launcher's own Update button runs
// (update.go) — the data protected first, the agent's edits kept as a commit, the stack required to
// come up on the new code, and everything put back when it does not.
//
// What Beta does not change is the launcher and the desktop shell around it: those are binaries in
// a signed release and move only with one, whichever channel is chosen. The app says so beside the
// switch, because "Beta" alone reads as if the whole application followed main.
//
// Going back to Stable moves nothing. A checkout ahead of the release stays where it is (catchup.go
// never moves one back, decidePosition), and the next release that contains its commit catches it
// up the ordinary way.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"time"
)

// Channel is one of the two.
type Channel string

const (
	ChannelStable Channel = "stable"
	ChannelBeta   Channel = "beta"
)

// ParseChannel reads a channel the app or the file named; ok is false for anything else.
func ParseChannel(value string) (Channel, bool) {
	switch Channel(strings.ToLower(strings.TrimSpace(value))) {
	case ChannelStable:
		return ChannelStable, true
	case ChannelBeta:
		return ChannelBeta, true
	}
	return "", false
}

// StoredChannel is what the operator chose, and Stable when they never did or the file says
// something else: an unreadable choice must not put an installation on unreleased code.
func StoredChannel(p Paths) Channel {
	if channel, ok := ParseChannel(readFile(p.Channel)); ok {
		return channel
	}
	return ChannelStable
}

// StoreChannel records the choice beside the mode and the language, in the data folder: it is the
// installation's, and a reinstalled launcher keeps it.
func StoreChannel(p Paths, channel Channel) error {
	if err := p.EnsureDirs(); err != nil {
		return err
	}
	return os.WriteFile(p.Channel, []byte(string(channel)+"\n"), 0o644)
}

// codeCommitLimit is how many of main's newest commits one check reads: enough to list what an
// update brings after a few weeks away, and one small request against the anonymous API's sixty an
// hour. A checkout further behind than that is offered the update with the list cut short.
const codeCommitLimit = 30

// codeBodyLimit caps the listing; thirty commits are a few hundred kilobytes at most.
const codeBodyLimit = 4 << 20

// CodeCommit is one commit of main, as the app lists it.
type CodeCommit struct {
	Commit  string `json:"commit"`
	Subject string `json:"subject"`
}

// CodeOffer is main's newest commit, when the checkout was never moved to it.
type CodeOffer struct {
	Commit  string `json:"commit"`
	Short   string `json:"short"`
	At      string `json:"at,omitempty"`
	Subject string `json:"subject"`
	// Commits are what the update brings, newest first, without merge commits — their subjects
	// name a branch, not a change. More says the list was cut at codeCommitLimit, or that the
	// checkout's own commit was not among those read, so there may be more than is listed.
	Commits []CodeCommit `json:"commits,omitempty"`
	More    bool         `json:"more,omitempty"`
	URL     string       `json:"url,omitempty"`
}

// CodeMark is where the checkout was last moved by a launcher, for the app to show.
type CodeMark struct {
	Commit string `json:"commit,omitempty"`
	Short  string `json:"short,omitempty"`
	At     string `json:"at,omitempty"`
}

// CodeUpdate is what became of the last update the launcher ran, kept in the launcher rather than
// asked of the app: the app is stopped and started again by it, and finds the outcome here when it
// is back — or, after a rollback, finds the version from before running and the reason here.
type CodeUpdate struct {
	State string `json:"state"` // idle, running, done or failed
	Error string `json:"error,omitempty"`
	At    string `json:"at,omitempty"`
	Job   string `json:"job,omitempty"`
	// Step is the part of a running update under way, and StepAt when it began: download,
	// environment, app or restart (codeStep). Without them the app had a spinner and nothing else for
	// the ten minutes a new environment can take on Windows, and could not tell slow from stuck.
	Step   string `json:"step,omitempty"`
	StepAt string `json:"step_at,omitempty"`
}

// CodeStatus is the channel's part of the launcher's status.
type CodeStatus struct {
	Channel string     `json:"channel"`
	Current *CodeMark  `json:"current,omitempty"`
	Offer   *CodeOffer `json:"offer,omitempty"`
	Checked string     `json:"checked,omitempty"`
	Error   string     `json:"error,omitempty"`
	Update  CodeUpdate `json:"update"`
}

// mainCommit is as much of GitHub's commit listing as the offer needs.
type mainCommit struct {
	SHA    string `json:"sha"`
	Commit struct {
		Message   string `json:"message"`
		Committer struct {
			Date time.Time `json:"date"`
		} `json:"committer"`
	} `json:"commit"`
	Parents []struct {
		SHA string `json:"sha"`
	} `json:"parents"`
}

// fetchMainCommits lists main's newest commits, newest first. One listing rather than main's head
// and then a comparison: the comparison answers with every changed file and its patch, megabytes
// for a busy week, and the listing already says both what main's head is and what came before it.
func fetchMainCommits(ctx context.Context) ([]mainCommit, error) {
	body, err := getLimited(ctx, fmt.Sprintf("%s/commits?sha=%s&per_page=%d", releasesAPI(), branch, codeCommitLimit), codeBodyLimit)
	if err != nil {
		return nil, err
	}
	var commits []mainCommit
	if err := json.Unmarshal(body, &commits); err != nil {
		return nil, fmt.Errorf("the commit listing is not what GitHub returns: %w", err)
	}
	if len(commits) == 0 || commits[0].SHA == "" {
		return nil, fmt.Errorf("GitHub listed no commits on %s", branch)
	}
	return commits, nil
}

func subjectOf(message string) string {
	subject, _, _ := strings.Cut(strings.TrimSpace(message), "\n")
	return strings.TrimSpace(subject)
}

// codeOfferFor decides whether main has something the checkout was never moved to. The rule:
//
//  1. main's head is the checkout's commit: nothing to offer;
//  2. the checkout's commit is among the commits read: offer the head, listing what lies between;
//  3. it is not among them: offer the head only when it is newer than the checkout's own time — a
//     checkout further behind than the listing reaches is behind, while one whose commit main does
//     not have at all and that is newer (a fork's, or moved on by hand) is not something main
//     improves on. A checkout with no record at all is offered the head: Beta is the operator's
//     yes to main, and the update records where it moved for every check after it.
func codeOfferFor(mark codeMark, found bool, commits []mainCommit, repo string) *CodeOffer {
	if len(commits) == 0 {
		return nil
	}
	head := commits[0]
	if found && mark.Commit != "" && sameCommit(mark.Commit, head.SHA) {
		return nil
	}
	offer := &CodeOffer{Commit: head.SHA, Short: shortSHA(head.SHA), Subject: subjectOf(head.Commit.Message)}
	if !head.Commit.Committer.Date.IsZero() {
		offer.At = head.Commit.Committer.Date.UTC().Format(time.RFC3339)
	}
	reached := false
	for _, commit := range commits {
		if found && mark.Commit != "" && sameCommit(mark.Commit, commit.SHA) {
			reached = true
			break
		}
		if len(commit.Parents) > 1 {
			continue
		}
		offer.Commits = append(offer.Commits, CodeCommit{Commit: commit.SHA, Subject: subjectOf(commit.Commit.Message)})
	}
	if !reached {
		if found && !mark.At.IsZero() && !head.Commit.Committer.Date.After(mark.At) {
			return nil
		}
		offer.More = true
	}
	if repo != "" {
		offer.URL = "https://github.com/" + repo + "/commit/" + head.SHA
		if reached {
			offer.URL = "https://github.com/" + repo + "/compare/" + mark.Commit + "..." + head.SHA
		}
	}
	return offer
}

// shortSHA is a commit as the app shows one, the length git itself abbreviates to.
func shortSHA(commit string) string {
	if len(commit) > 7 {
		return commit[:7]
	}
	return commit
}

func markForApp(mark codeMark) *CodeMark {
	if mark.Commit == "" && mark.At.IsZero() {
		return nil
	}
	out := &CodeMark{Commit: mark.Commit, Short: shortSHA(mark.Commit)}
	if !mark.At.IsZero() {
		out.At = mark.At.UTC().Format(time.RFC3339)
	}
	return out
}

// errDockerChannel is the answer to the channel in Docker mode, where the stack is the images'.
var errDockerChannel = errors.New("the update channel belongs to the native installation: in Docker mode the stack runs the published images and is updated with them")

// CheckCode asks once whether main holds a commit the checkout was never moved to, and records the
// answer for the status. The release check's cadence runs it on Beta, and so does the app's Check
// button; on Stable it is never asked, so an installation that did not choose Beta makes no request
// it did not make before.
func (a *App) CheckCode(ctx context.Context) (*CodeOffer, error) {
	if !a.Native() {
		return nil, errDockerChannel
	}
	if !exists(a.paths.Bot) {
		return nil, nil
	}
	record := func(offer *CodeOffer, current *CodeMark, err error) {
		a.mu.Lock()
		defer a.mu.Unlock()
		a.codeChecked = time.Now()
		if err != nil {
			a.codeErr = err.Error()
			return
		}
		a.codeErr = ""
		a.codeOffer, a.codeCurrent = offer, current
	}
	mark, found, err := checkoutMark(ctx, a.native.gitRunner(), "daedalus")
	if err != nil {
		err = fmt.Errorf("where the checkout stands cannot be read: %w", err)
		record(nil, nil, err)
		return nil, err
	}
	commits, err := fetchMainCommits(ctx)
	if err != nil {
		a.log("could not ask GitHub for main's newest commit: %v", err)
		record(nil, nil, err)
		return nil, err
	}
	repo := repoPath(botRemote())
	offer := codeOfferFor(mark, found, commits, repo)
	a.mu.Lock()
	same := offer != nil && a.codeOffer != nil && a.codeOffer.Commit == offer.Commit
	a.mu.Unlock()
	record(offer, markForApp(mark), nil)
	if offer != nil && !same {
		a.log("main is at %s (%s), newer than the checkout's %s: the app offers it on the Beta channel", offer.Short, offer.Subject, mark.describe())
	}
	return offer, nil
}

// SetChannel records the operator's choice. Beta is checked at once, so the answer the app reads
// right after already says whether main has something newer; Stable forgets what Beta found, and
// moves nothing back (see the top of this file).
func (a *App) SetChannel(ctx context.Context, channel Channel) error {
	if !a.Native() {
		return errDockerChannel
	}
	if err := StoreChannel(a.paths, channel); err != nil {
		return err
	}
	a.log("the update channel is now %s", channel)
	if channel == ChannelStable {
		a.mu.Lock()
		a.codeOffer, a.codeErr = nil, ""
		a.mu.Unlock()
		return nil
	}
	_, _ = a.CheckCode(ctx)
	return nil
}

// codeStatus is the channel's part of the status. Called with a.mu held.
func (a *App) codeStatus() CodeStatus {
	status := CodeStatus{Channel: string(StoredChannel(a.paths)), Current: a.codeCurrent, Error: a.codeErr, Update: a.codeUpdate}
	if status.Update.State == "" {
		status.Update.State = "idle"
	}
	if status.Channel == string(ChannelBeta) {
		status.Offer = a.codeOffer
	}
	if !a.codeChecked.IsZero() {
		status.Checked = a.codeChecked.UTC().Format(time.RFC3339)
	}
	return status
}

// noteCodeMoved reads where an update left the checkout, so the status stops offering what is now
// in place without another request to GitHub.
func (a *App) noteCodeMoved(ctx context.Context) {
	if !a.Native() || !exists(a.paths.Bot) {
		return
	}
	mark, _, err := checkoutMark(ctx, a.native.gitRunner(), "daedalus")
	if err != nil {
		return
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	a.codeCurrent = markForApp(mark)
	if a.codeOffer != nil && mark.Commit != "" && sameCommit(mark.Commit, a.codeOffer.Commit) {
		a.codeOffer = nil
	}
}
