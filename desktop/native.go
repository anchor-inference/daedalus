package main

// Native mode: the launcher is the supervisor of the supervisor.
//
// In Docker mode the launcher hands the stack to compose and compose keeps it alive. Here there is
// nothing under the launcher but the operating system, so the launcher does the job compose did: it
// starts launcher/supervisor.py under the runtime's python, keeps its output in a rotated log,
// starts it again when it dies, and stops it when the launcher quits. The supervisor's own job is
// unchanged — it is still the thing that preflights a change, restarts the bot and rolls a bad
// revision back — and that is the whole point of running it here rather than rewriting it in Go.
//
// Applying a local change is therefore two hops and not one: the launcher asks the supervisor to
// restart over its socket, and the supervisor preflights the commit on a detached copy of itself
// before it re-execs the bot. Stopping and starting the process from here would skip the check.

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

// defaultKeyproxyPort is where the key proxy answers on the loopback interface in native mode. The
// container publishes nothing, so this is the first port the installation actually occupies beyond
// the app's own; KEYPROXY_PORT in the env file moves it.
const defaultKeyproxyPort = "3201"

// defaultSupervisorPort is the loopback port the supervisor listens on where unix sockets are not
// available. Windows only: everywhere else the socket is a file in the state directory, which no
// other process on the machine can even see.
const defaultSupervisorPort = "8769"

// healthySeconds is how long a child has to stay up for its start to count as a good one. Under it,
// the restart delay doubles; over it, the delay goes back to where it started.
const healthySeconds = 60

// logLimitBytes is how large the supervisor's log grows before the launcher rolls it over, and
// logKeep is how many rolled files are kept. The supervisor writes its own copy into the state
// directory as well; this is the launcher's, and it is the one that holds a crash that happened
// before the state directory was writable.
const (
	logLimitBytes = 8 << 20
	logKeep       = 3
)

// backoffFor is the delay before the n-th consecutive failed start. Doubling from a second to a
// minute: fast enough that a transient failure costs nothing, slow enough that a process which
// cannot start at all does not spin.
func backoffFor(consecutive int) time.Duration {
	if consecutive <= 1 {
		return time.Second
	}
	delay := time.Second << (consecutive - 1)
	if delay > 60*time.Second {
		return 60 * time.Second
	}
	return delay
}

// rotateLog moves a log out of the way once it has grown past limit, keeping the last few. It is
// called before a process is started, not while it is writing, so nothing is ever moved out from
// under an open file descriptor.
func rotateLog(path string, limit int64, keep int) error {
	info, err := os.Stat(path)
	if err != nil || info.Size() < limit {
		return nil
	}
	_ = os.Remove(fmt.Sprintf("%s.%d", path, keep))
	for i := keep - 1; i >= 1; i-- {
		_ = os.Rename(fmt.Sprintf("%s.%d", path, i), fmt.Sprintf("%s.%d", path, i+1))
	}
	return os.Rename(path, path+".1")
}

// liveChildren holds the pid of every child a Process of this launcher is running right now. Their
// records are in the same folder as a dead launcher's, and nothing in a record tells the two apart:
// a Start made while the children were up — the page's button after a start that timed out — found
// its own supervisor, key proxy and browser daemon there, stopped them as "left running by a
// launcher that did not stop it", and the loops that keep them alive started them straight again.
var liveChildren sync.Map

// Process is one long-lived child the launcher keeps alive: the supervisor, and the key proxy
// beside it. Everything about it is decided before it starts, so the supervising goroutine has one
// job — start it, wait for it, start it again — and can be tested against a child that is a shell.
type Process struct {
	Name    string
	Argv    []string
	Dir     string
	Env     []string
	LogPath string
	Log     func(string, ...any)
	// PidFile is where the running child is recorded (orphans.go), or empty for none.
	PidFile string
	// HoldStdin gives the child a pipe this process holds the other end of. A child that reads it to its
	// end learns that this process has gone, however it went, which no signal can promise.
	HoldStdin bool
	// NewSession puts the child in a session of its own, away from any terminal the launcher has.
	NewSession bool

	mu       sync.Mutex
	cmd      *exec.Cmd
	stopping bool
	starts   int
	failures int
	lastErr  string
	done     chan struct{}
}

// Start runs the child and keeps running it until Stop. It returns as soon as the first attempt has
// been made: a child that cannot start is a state the page shows, not a reason for the launcher to
// exit.
func (pr *Process) Start(ctx context.Context) {
	pr.mu.Lock()
	if pr.done != nil {
		pr.mu.Unlock()
		return
	}
	pr.done = make(chan struct{})
	pr.stopping = false
	done := pr.done
	pr.mu.Unlock()
	go pr.supervise(ctx, done)
}

func (pr *Process) supervise(ctx context.Context, done chan struct{}) {
	defer close(done)
	for {
		started := time.Now()
		err := pr.runOnce(ctx)
		if pr.stopped() || ctx.Err() != nil {
			return
		}
		if time.Since(started) > healthySeconds*time.Second {
			pr.mu.Lock()
			pr.failures = 0
			pr.mu.Unlock()
		}
		pr.mu.Lock()
		pr.failures++
		attempt := pr.failures
		if err != nil {
			pr.lastErr = err.Error()
		}
		pr.mu.Unlock()
		delay := backoffFor(attempt)
		pr.logf("%s exited (%v); starting it again in %s", pr.Name, err, delay)
		select {
		case <-ctx.Done():
			return
		case <-time.After(delay):
		}
		if pr.stopped() {
			return
		}
	}
}

// runOnce starts the child once and waits for it. The log file is opened here rather than kept
// open, so a rotation between two starts takes effect on the next one.
func (pr *Process) runOnce(ctx context.Context) error {
	if pr.LogPath != "" {
		if err := os.MkdirAll(filepath.Dir(pr.LogPath), 0o755); err != nil {
			return err
		}
		if err := rotateLog(pr.LogPath, logLimitBytes, logKeep); err != nil {
			return err
		}
	}
	cmd := exec.Command(pr.Argv[0], pr.Argv[1:]...)
	cmd.Dir = pr.Dir
	cmd.Env = pr.Env
	var logFile *os.File
	if pr.LogPath != "" {
		file, err := os.OpenFile(pr.LogPath, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
		if err != nil {
			return err
		}
		logFile = file
		cmd.Stdout, cmd.Stderr = file, file
	}
	setProcessGroup(cmd)
	if pr.NewSession {
		ownSession(cmd)
	}
	var held *os.File
	if pr.HoldStdin {
		read, write, err := os.Pipe()
		if err != nil {
			if logFile != nil {
				logFile.Close()
			}
			return err
		}
		defer read.Close()
		cmd.Stdin, held = read, write
		defer held.Close()
	}
	// Asking whether the child was stopped and starting it are one step under the lock. Start returns
	// before this loop has started anything, so a Stop right after it found no child to signal and
	// returned — and the child started a moment later ran on with nothing that would ever stop it: a
	// tunnel turned off just after it was turned on stayed up. Now either the child is started and
	// Stop sees it, or Stop came first and it is never started.
	pr.mu.Lock()
	if pr.stopping {
		pr.mu.Unlock()
		if logFile != nil {
			logFile.Close()
		}
		return nil
	}
	if err := cmd.Start(); err != nil {
		pr.mu.Unlock()
		if logFile != nil {
			logFile.Close()
		}
		return err
	}
	pr.cmd = cmd
	pr.starts++
	pr.mu.Unlock()
	pr.logf("%s started pid=%d", pr.Name, cmd.Process.Pid)
	liveChildren.Store(cmd.Process.Pid, struct{}{})
	writeChildRecord(pr.PidFile, ChildRecord{Name: pr.Name, PID: cmd.Process.Pid, Program: childProgram(pr.Argv), Started: time.Now().UTC(), IsolatedConsole: runtime.GOOS == "windows"})
	err := cmd.Wait()
	removeChildRecord(pr.PidFile, cmd.Process.Pid)
	liveChildren.Delete(cmd.Process.Pid)
	if logFile != nil {
		logFile.Close()
	}
	return err
}

// Stop ends the child and the loop that keeps it alive. The whole process group goes, because the
// supervisor starts the bot in a session of its own and the bot starts tools in theirs: signalling
// only the supervisor would leave the agent running with nothing above it.
func (pr *Process) Stop(ctx context.Context) {
	pr.mu.Lock()
	pr.stopping = true
	cmd, done := pr.cmd, pr.done
	pr.done = nil
	pr.mu.Unlock()
	if cmd == nil || cmd.Process == nil {
		return
	}
	terminateGroup(cmd)
	select {
	case <-waitFor(done):
	case <-time.After(40 * time.Second):
		// The bot is given 25 seconds to drain a run by the supervisor; past that the operator is
		// waiting on something that is not coming back.
		pr.logf("%s did not stop in time; killing it", pr.Name)
		killGroup(cmd)
		<-waitFor(done)
	case <-ctx.Done():
	}
}

func waitFor(done chan struct{}) <-chan struct{} {
	if done == nil {
		closed := make(chan struct{})
		close(closed)
		return closed
	}
	return done
}

func (pr *Process) stopped() bool {
	pr.mu.Lock()
	defer pr.mu.Unlock()
	return pr.stopping
}

// Running reports whether the child is up right now.
func (pr *Process) Running() bool {
	pr.mu.Lock()
	defer pr.mu.Unlock()
	return pr.cmd != nil && pr.cmd.Process != nil && (pr.cmd.ProcessState == nil || !pr.cmd.ProcessState.Exited())
}

// Starts is how many times the child has been started, which is how the page distinguishes a
// process that is up from one that is being restarted over and over.
func (pr *Process) Starts() int {
	pr.mu.Lock()
	defer pr.mu.Unlock()
	return pr.starts
}

func (pr *Process) logf(format string, args ...any) {
	if pr.Log != nil {
		pr.Log(format, args...)
	}
}

// child is a process the launcher keeps alive. Native holds its three through this, so the order
// they are stopped in can be tested without starting anything.
type child interface {
	Start(ctx context.Context)
	Stop(ctx context.Context)
}

// Native is the whole of the native installation the launcher owns: the runtime it downloads, the
// supervisor it keeps alive, the key proxy beside it, and the terminal, browser and desktop daemons.
type Native struct {
	paths Paths
	log   func(string, ...any)

	supervisor child
	keyproxy   child
	ptyd       child
	browserd   child
	// browserdUser is the second browser daemon, for the operator's own Chrome (userbrowser.go).
	browserdUser child
	deskd        child
	// guestDoor and guestFront are the door strangers' agents arrive at, and the process that holds its
	// port (guest.go); nil when this checkout carries no door.
	guestDoor  child
	guestFront child
	git        string

	// guestWall names what the door runs inside, for the Health screen (guest.go).
	guestWall string
	// tunnel is the public address, if the operator opened one.
	tunnel     *tunnels
	tunnelOnce sync.Once

	// bootID is the id the running supervisor was given, which the app echoes (ready.go).
	bootID string
	// strictHealth is set for the start that ends an upgrade or an update: only an answer carrying
	// bootID counts (ready.go). An ordinary start also takes an older app's answer without one.
	strictHealth bool

	// What the progress page is told: which piece of a start this is, and what inside it is moving.
	// Both are optional — the command line has no page to draw and passes neither.
	stage    func(Stage)
	activity reporter

	// seed is what the installation carries of its release (seed.go), opened on the first Ensure.
	seed       *Seed
	seedOpened bool
	// release is the seed's code with its commit, its time and its history, read on the first start
	// that compares the checkout with it (catchup.go).
	release     releaseCode
	releaseOK   bool
	releaseRead bool
}

func NewNative(p Paths, log func(string, ...any)) *Native {
	return &Native{paths: p, log: log}
}

// OnProgress is how the launcher's page follows a start. Without it nothing here changes: the
// reports are made through these two and both are checked before they are called.
func (n *Native) OnProgress(stage func(Stage), activity func(Activity)) {
	n.stage, n.activity = stage, activity
}

func (n *Native) enter(stage Stage) {
	if n.stage != nil {
		n.stage(stage)
	}
}

// openSeed opens what the installation carries once per launcher: it does not change under a
// running one, and an upgrade that brings a new seed restarts the launcher.
func (n *Native) openSeed() *Seed {
	if !n.seedOpened {
		n.seed, n.seedOpened = OpenSeed(n.log), true
	}
	return n.seed
}

// venvPython is the interpreter everything native runs through: the supervisor, the key proxy and
// every command the launcher asks the installation to run for it.
func (n *Native) venvPython() string { return venvPython(n.paths) }

func venvPython(p Paths) string {
	if runtime.GOOS == "windows" {
		return filepath.Join(p.RuntimeVenv, "Scripts", "python.exe")
	}
	return filepath.Join(p.RuntimeVenv, "bin", "python")
}

func uvBinary(p Paths) string {
	if runtime.GOOS == "windows" {
		return filepath.Join(p.RuntimeUV, "uv.exe")
	}
	return filepath.Join(p.RuntimeUV, "uv")
}

// Ensure brings the whole runtime into being, in the order the pieces depend on each other: uv
// first because it installs the interpreter, then the interpreter, then the two binaries the tools
// need, then the environment the app runs in. Every step is a no-op once it has been done, so this
// is also what a warm start runs, and on a warm start it costs one stat per tool.
func (n *Native) Ensure(ctx context.Context) error {
	downloaded, err := n.ensureTools(ctx)
	if err != nil {
		return err
	}
	seed := n.openSeed()
	n.enter(StageCheckouts)
	if err := ensureReposFrom(ctx, n.paths, n.gitRunner(), n.log, n.activity, seed); err != nil {
		return err
	}
	n.enter(StageEnvironment)
	if err := n.syncVenv(ctx); err != nil {
		return err
	}
	if err := n.ensureApp(ctx); err != nil {
		return err
	}
	if downloaded > 0 {
		n.log("the runtime is installed: %.0f MB of archives downloaded into %s, plus the interpreter and the environment uv fetches", float64(downloaded)/1e6, n.paths.Runtime)
	}
	return nil
}

// EnsureTools is the part of Ensure a move of the checkout needs before it moves anything: uv, the
// interpreter and git. The environment is left alone — it is built for the checkout as it is, and
// a move is about to change that checkout; building it first, for the tree being left, cost an
// update a sync of the old lock (offline, one that could not even succeed).
func (n *Native) EnsureTools(ctx context.Context) error {
	_, err := n.ensureTools(ctx)
	return err
}

func (n *Native) ensureTools(ctx context.Context) (int64, error) {
	if err := n.paths.EnsureNativeDirs(); err != nil {
		return 0, err
	}
	n.enter(StageRuntime)
	seed := n.openSeed()
	uv, err := pick(uvDownloads, runtime.GOOS, runtime.GOARCH)
	if err != nil {
		return 0, fmt.Errorf("uv: %w", err)
	}
	rg, err := pick(ripgrepDownloads, runtime.GOOS, runtime.GOARCH)
	if err != nil {
		return 0, fmt.Errorf("ripgrep: %w", err)
	}
	// Each archive reports itself as it goes — its own bytes against its own pinned size, read from
	// the network or from the installation's copy — so the page's bar is about the one thing that is
	// moving rather than a total the copy taken from the installation would make jump.
	var downloaded int64
	got, err := installToolFrom(ctx, n.paths, uv, n.paths.RuntimeUV, n.log, n.activity, seed)
	if err != nil {
		return 0, err
	}
	downloaded += got
	got, err = installToolFrom(ctx, n.paths, rg, n.paths.RuntimeBin, n.log, n.activity, seed)
	if err != nil {
		return 0, err
	}
	downloaded += got
	gitPath, got, err := ensureGitFrom(ctx, n.paths, n.log, n.activity, seed)
	if err != nil {
		return 0, err
	}
	n.git, downloaded = gitPath, downloaded+got
	if err := n.ensurePython(ctx); err != nil {
		return 0, err
	}
	return downloaded, nil
}

// ensurePython asks uv for a managed CPython inside the runtime folder. uv checks its own downloads
// against the hashes python-build-standalone publishes, so there is no second table here; what this
// controls is where it lands, which is the folder the installation owns and nothing else. When the
// installation carries the interpreter (seed.go), uv is pointed at that copy as its mirror and
// installs it without the network — and checks it against the same built-in hash.
func (n *Native) ensurePython(ctx context.Context) error {
	if _, err := os.Stat(n.paths.stamp("python")); err == nil {
		return nil
	}
	env := n.runtimeEnv()
	d, pinned := pythonDownloads[platformKey(runtime.GOOS, runtime.GOARCH)]
	mirror, carried := "", false
	if pinned {
		mirror, carried = n.openSeed().pythonMirror(d, n.log)
	}
	install := func(env []string) (string, error) {
		cmd := exec.CommandContext(ctx, uvBinary(n.paths), "python", "install", pythonVersion)
		cmd.Env = env
		return n.runUV(cmd, Activity{Kind: "python", Name: "python " + pythonVersion})
	}
	var out string
	var err error
	if carried {
		n.log("installing python %s from the copy that came with the installation", pythonVersion)
		out, err = install(append(env, "UV_PYTHON_INSTALL_MIRROR="+mirror))
		if err != nil {
			// The copy is the pinned one, so this is uv wanting a different build than the table
			// names — a uv raised without the table. The network still has it.
			n.log("uv did not take python from the installation's copy (%s); downloading it", lastLine(out))
		}
	}
	if !carried || err != nil {
		n.log("installing python %s", pythonVersion)
		out, err = install(env)
	}
	if err != nil {
		return fmt.Errorf("python %s could not be installed: %s", pythonVersion, strings.TrimSpace(out))
	}
	return os.WriteFile(n.paths.stamp("python"), []byte(pythonVersion+"\n"), 0o644)
}

// syncVenv builds the environment the app runs in, from the checkout's own lock file. It is skipped
// when the environment already matches what the checkout declares — the same stamp the supervisor
// uses, so the two never sync over each other.
//
// With the installation's package cache laid out (seed.go) the build is tried offline first: every
// package of the release's lock is in it, so asking PyPI for anything would only be waiting on the
// network. A checkout whose lock is not the release's — moved on by an update — or a cache that turns
// out to miss something is built online, from the same cache, which then fetches only what it lacks.
func (n *Native) syncVenv(ctx context.Context) error {
	if !exists(n.paths.Bot) {
		return errors.New("the checkout is missing; the runtime cannot be built from it")
	}
	// The checkout may have just been cloned or moved: the environment is the one for its lock.
	n.paths.selectEnv()
	// Read before anything is pruned: the environment that holds an extra may be the one about to go.
	extras := installedExtras(n.paths)
	if n.venvMatchesCheckout() {
		n.carryExtras(ctx, n.paths.Bot, n.paths.RuntimeVenv, extras, false)
		pruneEnvs(n.paths, n.log)
		return nil
	}
	seed := n.openSeed()
	offline := false
	if seedWheels(n.paths, seed, n.log, n.activity) {
		wheels, _ := seed.wheels()
		digest, err := dependencyDigest(n.paths.Bot)
		offline = err == nil && wheels.Lock == digest
	}
	sync := func(extra ...string) (string, error) {
		cmd := exec.CommandContext(ctx, uvBinary(n.paths), append([]string{"sync", "--frozen", "--inexact"}, extra...)...)
		cmd.Dir = n.paths.Bot
		cmd.Env = n.runtimeEnv()
		return n.runUV(cmd, Activity{Kind: "packages", Name: "packages", Unit: unitPackages})
	}
	var out string
	var err error
	if offline {
		n.log("building the environment from the packages that came with the installation")
		if out, err = sync("--offline"); err != nil {
			n.log("the installation's packages were not enough (%s); building online", lastLine(out))
		}
	}
	if !offline || err != nil {
		n.log("building the environment (this is the long part of a first run, and quick when the next version's was prepared)")
		out, err = sync()
	}
	if err != nil {
		return fmt.Errorf("the environment could not be built: %s", strings.TrimSpace(out))
	}
	if err := n.stampVenv(); err != nil {
		return err
	}
	n.carryExtras(ctx, n.paths.Bot, n.paths.RuntimeVenv, extras, false)
	pruneEnvs(n.paths, n.log)
	return nil
}

// runUV runs uv and turns what it prints into the page's progress: each line it writes is a line of
// the launcher's commentary, so the live line under the stage list is uv's own, and the packages it
// starts and finishes fetching or building are counted. uv draws its progress bars only on a
// terminal, and a launcher under the application has none; these lines are what it says instead.
func (n *Native) runUV(cmd *exec.Cmd, activity Activity) (string, error) {
	cmd.Env = append(cmd.Env, "UV_NO_PROGRESS=1", "NO_COLOR=1")
	report := n.activity
	report.report(activity)
	return runStreaming(cmd, func(line string) {
		trimmed := strings.TrimSpace(line)
		if trimmed == "" {
			return
		}
		// One "+ package==version" line per package arrives at the end, all at once: counted, not
		// printed, or they would push everything that said something out of the page's log.
		if strings.HasPrefix(trimmed, "+ ") || strings.HasPrefix(trimmed, "- ") || strings.HasPrefix(trimmed, "~ ") {
			return
		}
		n.log("uv: %s", trimmed)
		switch {
		case strings.HasPrefix(trimmed, "Downloading "), strings.HasPrefix(trimmed, "Building "):
			activity.Total++
		case strings.HasPrefix(trimmed, "Downloaded "), strings.HasPrefix(trimmed, "Built "):
			activity.Done++
		}
		activity.Name = trimmed
		report.report(activity)
	})
}

// lastLine is the last thing a program said, for a log line that has room for one.
func lastLine(out string) string {
	lines := strings.Split(strings.TrimSpace(out), "\n")
	return strings.TrimSpace(lines[len(lines)-1])
}

// prepareEnv builds the environment a checkout at project would run in — a staged release, say —
// beside the one in use, before anything of the installation is switched. Only the third-party
// dependencies are installed: the project itself is installed as a pointer to where it is, and
// where it is now is the staging folder, not the data folder it will run from. The pointer is made
// by the next start's syncVenv, which is quick because everything heavy is already here. The
// environment in use is not touched, so a switch that is refused or rolled back leaves the installation exactly as it was, down to its interpreter.
func (n *Native) prepareEnv(ctx context.Context, project string) (string, error) {
	digest, err := dependencyDigest(project)
	if err != nil {
		return "", err
	}
	dir := envDir(n.paths, digest)
	if dir == n.paths.RuntimeVenv {
		return dir, nil
	}
	extras := installedExtras(n.paths)
	env := n.runtimeEnv()
	for i, kv := range env {
		if strings.HasPrefix(kv, "UV_PROJECT_ENVIRONMENT=") {
			env[i] = "UV_PROJECT_ENVIRONMENT=" + dir
		}
	}
	sync := func(extra ...string) (string, error) {
		cmd := exec.CommandContext(ctx, uvBinary(n.paths), append([]string{"sync", "--frozen", "--inexact", "--no-install-local"}, extra...)...)
		cmd.Dir = project
		cmd.Env = env
		return runCmd(cmd)
	}
	// The tree being prepared is the release's own when an installation is brought up to the release
	// it was installed from (catchup.go): then every package, the agent core's wheel among them, is in
	// the package cache the installation carries, and the environment is built with no network at all.
	// Any other tree, or a cache that turns out to miss something, is built online from the same cache.
	offline := false
	seed := n.openSeed()
	if wheels, ok := seed.wheels(); ok && wheels.Lock == digest {
		offline = seedWheels(n.paths, seed, n.log, n.activity)
	}
	var out string
	if offline {
		n.log("building the next version's environment from the packages that came with the installation")
		if out, err = sync("--offline"); err != nil {
			n.log("the installation's packages were not enough (%s); building online", lastLine(out))
		}
	}
	if !offline || err != nil {
		if out, err = sync(); err != nil {
			return "", fmt.Errorf("the next version's environment could not be prepared: %s", strings.TrimSpace(out))
		}
	}
	n.carryExtras(ctx, project, dir, extras, true)
	now := time.Now()
	_ = os.Chtimes(dir, now, now)
	return dir, nil
}

// keptEnvs is how many environments stay besides the one in use: the one before it (the version
// a rollback returns to) and one more. They are a cache — uv rebuilds any of them from its own.
const keptEnvs = 2

// pruneEnvs removes environments beyond the newest few. Never the one in use.
func pruneEnvs(p Paths, log func(string, ...any)) {
	entries, err := os.ReadDir(p.RuntimeEnvs)
	if err != nil {
		return
	}
	type env struct {
		path string
		mod  time.Time
	}
	var others []env
	for _, entry := range entries {
		path := filepath.Join(p.RuntimeEnvs, entry.Name())
		if !entry.IsDir() || path == p.RuntimeVenv {
			continue
		}
		if info, err := entry.Info(); err == nil {
			others = append(others, env{path, info.ModTime()})
		}
	}
	sort.Slice(others, func(i, j int) bool { return others[i].mod.After(others[j].mod) })
	for i, e := range others {
		if i < keptEnvs {
			continue
		}
		if err := os.RemoveAll(e.path); err == nil && log != nil {
			log("removed an old environment: %s", e.path)
		}
	}
}

// dependencyStamp is the file the supervisor writes into the environment to record what it was
// built for. Writing the same file here means a first start does not sync a second time.
const dependencyStamp = ".daedalus-dependencies"

func (n *Native) venvMatchesCheckout() bool {
	want, err := dependencyDigest(n.paths.Bot)
	if err != nil {
		return false
	}
	body, err := os.ReadFile(filepath.Join(n.paths.RuntimeVenv, dependencyStamp))
	if err != nil {
		return false
	}
	return strings.TrimSpace(string(body)) == want
}

func (n *Native) stampVenv() error {
	want, err := dependencyDigest(n.paths.Bot)
	if err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(n.paths.RuntimeVenv, dependencyStamp), []byte(want), 0o644)
}

// gitRunner is how the checkouts are made and committed in native mode.
func (n *Native) gitRunner() gitRunner {
	git := n.git
	if git == "" {
		git = "git"
	}
	return func(ctx context.Context, name string, args ...string) (string, error) {
		cmd := exec.CommandContext(ctx, git, append([]string{"-C", filepath.Join(n.paths.Data, name)}, args...)...)
		cmd.Env = n.runtimeEnv()
		return runCmd(cmd)
	}
}

// searchPath is the PATH every native process runs with: the runtime's own binaries first, so the
// pinned ripgrep and the pinned git are the ones the agent's tools find, then what the launcher
// inherited, so everything else on the machine still works.
func (n *Native) searchPath() string {
	dirs := []string{n.paths.RuntimeBin, n.paths.RuntimeUV}
	if runtime.GOOS == "windows" {
		dirs = append(dirs, filepath.Join(n.paths.RuntimeGit, "cmd"), filepath.Join(n.paths.RuntimeGit, "usr", "bin"), filepath.Join(n.paths.RuntimeGit, "mingw64", "bin"))
	}
	if exists(n.paths.RuntimeNode) {
		node := n.paths.RuntimeNode
		if runtime.GOOS != "windows" {
			node = filepath.Join(node, "bin")
		}
		dirs = append(dirs, node)
	}
	dirs = append(dirs, filepath.Dir(venvPython(n.paths)))
	if inherited := os.Getenv("PATH"); inherited != "" {
		dirs = append(dirs, strings.Split(inherited, string(os.PathListSeparator))...)
	}
	return strings.Join(dirs, string(os.PathListSeparator))
}

// runtimeEnv is what uv and git run with: the launcher's environment, the runtime's PATH, and the
// two variables that keep uv inside the installation's own folder rather than in the user's cache
// and home directory.
func (n *Native) runtimeEnv() []string {
	env := pythonUTF8(environWithout(append([]string{"PATH", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "UV_PYTHON_INSTALL_DIR", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_MIRROR", "UV_OFFLINE"}, uvStaysHome...)...))
	return append(append(env,
		"PATH="+n.searchPath(),
		"UV_PROJECT_ENVIRONMENT="+n.paths.RuntimeVenv,
		"UV_PYTHON_INSTALL_DIR="+n.paths.RuntimePython,
		"UV_CACHE_DIR="+filepath.Join(n.paths.Runtime, "cache"),
		"UV_PYTHON="+pythonVersion,
		"GIT_TERMINAL_PROMPT=0",
	), uvStaysHomeEnv()...)
}

// uvStaysHome are the names that keep `uv python install` inside the runtime folder. Left to itself it
// also puts a python3.12 executable into ~/.local/bin and, on Windows, registers the interpreter in
// the user's registry (PEP 514) — both outside anything the installation owns, both still there after
// it is removed, and the second pointing every later installation's tools at this one's interpreter.
var uvStaysHome = []string{"UV_PYTHON_INSTALL_BIN", "UV_PYTHON_INSTALL_REGISTRY"}

func uvStaysHomeEnv() []string {
	return []string{"UV_PYTHON_INSTALL_BIN=0", "UV_PYTHON_INSTALL_REGISTRY=0"}
}

// pythonUTF8 puts a Python child in UTF-8 mode: its own output, the files it opens without naming an
// encoding, and the pipes it reads are UTF-8 whatever the machine's locale says. On Windows that is a
// code page — cp1252 on an English machine — so a printed arrow ended `daedalus check` with a
// UnicodeEncodeError, the logs the launcher keeps were written in one code page and read back as
// another, and a UTF-8 file read without an encoding came back as mojibake. PYTHONIOENCODING is the
// same promise for the standard streams of a Python too old or too embedded to honour the first.
func pythonUTF8(env []string) []string {
	out := make([]string, 0, len(env)+2)
	for _, kv := range env {
		key, _, _ := strings.Cut(kv, "=")
		if upper := strings.ToUpper(key); upper == "PYTHONUTF8" || upper == "PYTHONIOENCODING" {
			continue
		}
		out = append(out, kv)
	}
	return append(out, "PYTHONUTF8=1", "PYTHONIOENCODING=utf-8")
}

// environWithout is the process environment with some names taken out, so what follows can set them
// without the inherited value winning or appearing twice.
func environWithout(names ...string) []string {
	drop := make(map[string]bool, len(names))
	for _, name := range names {
		drop[strings.ToUpper(name)] = true
	}
	out := make([]string, 0, len(os.Environ()))
	for _, kv := range os.Environ() {
		if key, _, _ := strings.Cut(kv, "="); !drop[strings.ToUpper(key)] {
			out = append(out, kv)
		}
	}
	return out
}

// supervisorEnv is the environment the supervisor gets: every path it owns, the command it starts
// the bot with, and the values the env file carries. It is the same set of names the compose file
// passes into the container — the supervisor reads its world from the environment either way, which
// is what lets one supervisor serve both modes.
func supervisorEnv(p Paths, base []string, settings map[string]string) []string {
	env := append([]string(nil), base...)
	add := func(key, value string) {
		if value != "" {
			env = append(env, key+"="+value)
		}
	}
	add("DAEDALUS_NATIVE", "1")
	// The agent computes what it must never write into, and where its shell is on Windows, from the
	// folder the installation really lives in rather than from a constant naming a container's.
	add("DAEDALUS_RUNTIME", p.Runtime)
	// The local state holds the daemons' tokens and the browser profiles; sealed like the runtime.
	add("DAEDALUS_LOCAL", p.Local)
	add("DAEDALUS_BOT_REPO", p.Bot)
	add("DAEDALUS_STATE", p.State)
	add("DAEDALUS_WORKSPACES", p.Workspaces)
	// The provider keys are beside the checkouts rather than under the state directory, and the
	// launcher is the only thing that knows it: the agent needs the path to refuse a tool that reaches
	// for it, which it cannot do for a file it has never been told about.
	add("DAEDALUS_SECRETS", p.Secrets)
	if exe, err := os.Executable(); err == nil {
		add("DAEDALUS_LAUNCHER", exe)
	}
	// The Telegram bot token and the API hash live in this file. The agent needs the path in order
	// to refuse a tool that reaches for it, which it cannot do for a file it has never been told about.
	add("DAEDALUS_ENV_FILE", p.Env)
	add("DAEDALUS_SSH_SOURCE", p.SSH)
	// The host terminals: the daemon the launcher runs writes its endpoint and token here. Always
	// given, daemon or not — the directory then says why there is none.
	add("TERMINALS_HOST_DIR", ptydRunDir(p))
	// The browser daemon, the same way.
	add("BROWSER_HOST_DIR", browserdRunDir(p))
	// The user daemon, for the operator's own Chrome, the same way again.
	add("BROWSER_USER_DIR", browserdUserRunDir(p))
	// The desktop daemon, the same way. Only its run directory: the operator's token, which grants
	// the leases, is in its state directory, which the agent is never told about.
	add("COMPUTER_HOST_DIR", deskdRunDir(p))
	add("DAEDALUS_BOT_CMD", quoteArgv(venvPython(p))+" -m daedalus serve")
	add("DAEDALUS_PREFLIGHT_VENV", filepath.Join(p.Runtime, "preflight-venv"))
	add("UV_PROJECT_ENVIRONMENT", p.RuntimeVenv)
	// The app serves the operator's own machine and the services a session starts are reached there
	// too, with nothing published to a network; under the other loopback name, so that opening a
	// service does not hand it the session cookie, which goes by name and ignores ports.
	add("SERVICES_PUBLIC_HOST", "localhost")
	if supervisorOverTCP(p, runtime.GOOS) {
		add("DAEDALUS_SUPERVISOR_TCP", "127.0.0.1:"+parsePort(settings["DAEDALUS_SUPERVISOR_PORT"], defaultSupervisorPort))
	} else {
		add("DAEDALUS_SUPERVISOR_SOCKET", p.SupervisorSocket)
	}
	add("KEYPROXY_BASE_URL", "http://127.0.0.1:"+parsePort(settings["KEYPROXY_PORT"], defaultKeyproxyPort))
	// The remote door, by the same reading the tunnel's configuration takes of it (tunnel.go): the host
	// listens where tunneld's app front sends, whatever the file holds.
	add("REMOTE_DOOR_PORT", parsePort(settings["REMOTE_DOOR_PORT"], portDefaults["REMOTE_DOOR_PORT"]))
	add("REMOTE_LAN_PORT", parsePort(settings["REMOTE_LAN_PORT"], portDefaults["REMOTE_LAN_PORT"]))
	if exists(p.RuntimeBrowsers) {
		// Only once the browser extra has been installed: unset, the browser skills say the tools
		// are not there, which is true and is better than a path to an empty folder.
		add("PLAYWRIGHT_BROWSERS_PATH", p.RuntimeBrowsers)
	}
	for _, key := range []string{"API_PORT", "SERVICES_PORT_RANGE", "SERVICES_DOOR_PORT", "GUEST_DOOR_PORT", "TELEGRAM_BOT_TOKEN", "OWNER_USER_ID", "TELEGRAM_API_ID", "TELEGRAM_API_HASH", "MINIAPP_PUBLIC_URL", "DAEDALUS_SELFDEV_MODE", "GITHUB_TOKEN", "GITHUB_DAEDALUS_TOKEN", "DAEDALUS_GITHUB_ORG"} {
		add(key, settings[key])
	}
	return env
}

// keyproxyEnv is what the key proxy runs with. The provider keys come from the file the launcher
// keeps at 0600 outside every checkout, and they are read here rather than put in the supervisor's
// environment: the agent's process never holds a key in native mode either, which is the one part
// of the container's isolation that survives without a container. KEYPROXY_KEYS_FILE names that
// file so a key saved in Settings is written there by the proxy itself and read on the next call.
func keyproxyEnv(p Paths, base []string, keys map[string]string, settings map[string]string, home string) []string {
	env := append([]string(nil), base...)
	for key, value := range keys {
		if value != "" {
			env = append(env, key+"="+value)
		}
	}
	env = append(env,
		"KEYPROXY_PORT="+parsePort(settings["KEYPROXY_PORT"], defaultKeyproxyPort),
		"KEYPROXY_HOST=127.0.0.1",
		"KEYPROXY_KEYS_FILE="+p.KeyproxyEnv,
		"KEYPROXY_BUDGET_FLAG="+filepath.Join(p.State, "BUDGET_EXCEEDED"),
		"KEYPROXY_BUDGET_DB="+filepath.Join(p.State, "daedalus.sqlite"),
		"KEYPROXY_AGENT_API=http://127.0.0.1:"+parsePort(settings["API_PORT"], "8765"),
		"KEYPROXY_PROBE_DIRS="+p.HostProbe,
		"PYTHONPATH="+filepath.Join(p.Bot, "deploy", "keyproxy"),
	)
	if home != "" {
		env = append(env,
			"KEYPROXY_CODEX_AUTH="+filepath.Join(home, ".codex", "auth.json"),
			"KEYPROXY_GROK_AUTH="+filepath.Join(home, ".grok", "auth.json"),
			"KEYPROXY_CLAUDE_AUTH="+filepath.Join(home, ".claude", ".credentials.json"),
		)
	}
	return env
}

// quoteArgv wraps a path in quotes when it holds a space, because the supervisor's bot command is a
// command line and a Windows installation lives under a folder with a space in it more often than not.
func quoteArgv(path string) string {
	if strings.ContainsAny(path, " \t") {
		return `"` + path + `"`
	}
	return path
}

// Start brings the native installation up: the runtime, the key proxy, the supervisor, and then the
// wait for the app to answer. Calling it twice is calling it once — the processes are already there.
func (n *Native) Start(ctx context.Context) error {
	port, portWasFree, err := n.clearTheWay(ctx)
	if err != nil {
		return err
	}
	if err := n.Ensure(ctx); err != nil {
		return err
	}
	settings := readEnv(readFile(n.paths.Env))
	home, _ := os.UserHomeDir()
	base := n.childBase()
	if n.keyproxy == nil {
		n.keyproxy = &Process{
			Name:    "key proxy",
			Argv:    []string{n.venvPython(), filepath.Join(n.paths.Bot, "deploy", "keyproxy", "proxy.py")},
			Dir:     n.paths.Bot,
			Env:     guestProxyEnv(n.paths, keyproxyEnv(n.paths, base, readEnv(readFile(n.paths.KeyproxyEnv)), settings, home), settings),
			LogPath: filepath.Join(n.paths.RuntimeLogs, "keyproxy.log"),
			Log:     n.log,
			PidFile: filepath.Join(pidsDir(n.paths), "keyproxy.json"),
		}
	}
	if n.guestDoor == nil {
		var wall guestWall
		n.guestDoor, n.guestFront, wall = n.newGuestDoor(ctx, settings)
		n.guestWall = wall.name
	}
	if n.supervisor == nil {
		n.bootID = newBootID()
		writeBootRecord(n.paths, n.bootID)
		n.supervisor = &Process{
			Name:    "supervisor",
			Argv:    []string{n.venvPython(), filepath.Join(n.paths.Bot, "launcher", "supervisor.py")},
			Dir:     n.paths.Bot,
			Env:     append(guestHostEnv(n.paths, supervisorEnv(n.paths, base, settings), settings, n.guestDoor != nil, n.guestWall), append(n.appBundleEnv(ctx), "DAEDALUS_BOOT_ID="+n.bootID)...),
			LogPath: filepath.Join(n.paths.RuntimeLogs, "supervisor.log"),
			Log:     n.log,
			PidFile: filepath.Join(pidsDir(n.paths), "supervisor.json"),
		}
	}
	if n.ptyd == nil {
		n.ptyd = n.newPtyd()
	}
	// The terminal daemon first, and a few seconds to come up, so the agent finds it on its first
	// look rather than on its next retry. Start only launches the process; without the wait the
	// supervisor was the first of the two to run. A daemon that is slower than that is found later.
	if n.ptyd != nil {
		n.ptyd.Start(ctx)
		waitForPtyd(ctx, ptydRunDir(n.paths), 5*time.Second)
	}
	// The browser daemon after it, by the same reasoning. It starts no Chromium until the agent
	// opens a browser, so it is up in a moment.
	if n.browserd == nil {
		n.browserd = n.newBrowserd(ctx)
	}
	if n.browserd != nil {
		n.browserd.Start(ctx)
		waitForPtyd(ctx, browserdRunDir(n.paths), 5*time.Second)
	}
	// The operator's own Chrome: the extension folder brought up to this release, a connector the
	// operator registered pointed at this release's browserd, and the daemon the bridge reaches.
	// None of it stops a start — the agent's own browser and everything else work without it.
	n.prepareUserBrowser()
	if n.browserdUser == nil {
		n.browserdUser = n.newBrowserdUser()
	}
	if n.browserdUser != nil {
		n.browserdUser.Start(ctx)
		waitForPtyd(ctx, browserdUserRunDir(n.paths), 5*time.Second)
	}
	// The desktop daemon after them. It touches nothing on the screen until the operator grants a
	// lease, so it is up in a moment too.
	if n.deskd == nil {
		n.deskd = n.newDeskd()
	}
	if n.deskd != nil {
		n.deskd.Start(ctx)
		waitForPtyd(ctx, deskdRunDir(n.paths), 5*time.Second)
	}
	n.keyproxy.Start(ctx)
	// The door after the proxy it asks for a stand-in's words, and it waits for the token the app writes.
	if n.guestDoor != nil {
		n.guestDoor.Start(ctx)
		n.guestFront.Start(ctx)
	}
	n.supervisor.Start(ctx)
	// After everything it leads to, and it waits for nothing: a tunnel that cannot come up is shown in
	// the settings, and it leaves the rest of a start alone.
	n.tunnels().Start(ctx)
	n.enter(StageStart)
	n.log("waiting for the app to answer")
	expectBoot(port, n.expectation(portWasFree))
	return WaitReadyNative(ctx, port, nativeReadyTimeout)
}

// tunnels is the installation's public address (tunnel.go), made on first use because a Native that
// only answers a status never needs one.
func (n *Native) tunnels() *tunnels {
	n.tunnelOnce.Do(func() { n.tunnel = newTunnels(n.paths, n.log) })
	return n.tunnel
}

// childBase is the environment the supervisor and the key proxy start from — and through the
// supervisor the bot and every Python it runs — all in UTF-8 mode (pythonUTF8).
func (n *Native) childBase() []string {
	base := pythonUTF8(environWithout(append([]string{"PATH", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "UV_PYTHON_INSTALL_DIR", "UV_CACHE_DIR", "PYTHONPATH"}, uvStaysHome...)...))
	return append(append(base, "PATH="+n.searchPath(), "UV_PYTHON_INSTALL_DIR="+n.paths.RuntimePython, "UV_CACHE_DIR="+filepath.Join(n.paths.Runtime, "cache"), "UV_PYTHON="+pythonVersion), uvStaysHomeEnv()...)
}

// expectation is what this start's health check accepts (ready.go): the answer carrying this
// supervisor's boot id — and, for an ordinary start only, an older app's answer without one.
func (n *Native) expectation(portWasFree bool) bootExpectation {
	supervisor := n.supervisor
	alive := func() bool {
		running, ok := supervisor.(interface{ Running() bool })
		return ok && running.Running()
	}
	return bootExpectation{id: n.bootID, legacy: !n.strictHealth, portWasFree: portWasFree, alive: alive}
}

// clearTheWay is the first step of a start: what a launcher that died left running is stopped, the
// ports another program holds are left to it and this installation moves off them (ports.go), and
// then the app's port has to be free — or an answer on it after the start would not be this start's.
// A supervisor this launcher already runs is the one exception: Start is idempotent.
func (n *Native) clearTheWay(ctx context.Context) (string, bool, error) {
	if err := StopOrphans(ctx, n.paths, n.log); err != nil {
		return "", false, err
	}
	if n.supervisor != nil {
		return APIPort(n.paths), true, nil
	}
	ours := func(key string, port int) bool {
		return key == "API_PORT" && answersWithOurBoot(n.paths, port)
	}
	if err := settlePorts(n.paths, ModeNative, ours, n.log); err != nil {
		return "", false, err
	}
	port := APIPort(n.paths)
	if portAnswers(port) {
		// Every port another program held has been moved off, so what answers here is a bot this
		// installation started — one whose supervisor died first, which no record names and so no
		// stop reached — or something that took the port in the moment since the check. Starting
		// beside the first would put two bots on one database.
		return port, false, fmt.Errorf("a Daedalus this installation started earlier still answers on the app's port %s, and no record of it is left to stop it by; end that process and start again", port)
	}
	return port, true, nil
}

// newPtyd is the terminal daemon's process, or nil when this build carries none; then the run
// directory is left saying so, and the app shows host terminals unavailable with that reason.
func (n *Native) newPtyd() child {
	exe, _ := os.Executable()
	binary := ptydBinary(exe, os.Getenv, exists)
	run := ptydRunDir(n.paths)
	if binary == "" {
		n.log("%s", noPtydReason)
		if err := markPtyd(run, noPtydReason); err != nil {
			n.log("the terminal daemon's directory: %v", err)
		}
		return nil
	}
	if err := markPtyd(run, ""); err != nil {
		n.log("the terminal daemon's directory: %v", err)
	}
	base := environWithout("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "UV_PYTHON_INSTALL_DIR", "UV_CACHE_DIR", "UV_PYTHON", "PYTHONPATH")
	scope := ptydScope(context.Background(), exec.LookPath, runProbe)
	if scope == nil && runtime.GOOS == "linux" {
		n.log("no systemd user manager to give the terminal daemon a group of its own; host commands run without a memory cap")
	}
	return &Process{
		Name:    "terminal daemon",
		Argv:    ptydArgv(binary, n.paths, scope),
		Dir:     n.paths.Data,
		Env:     ptydEnv(base, n.runtimeTools()),
		LogPath: filepath.Join(n.paths.RuntimeLogs, "ptyd.log"),
		Log:     n.log,
		PidFile: filepath.Join(pidsDir(n.paths), "ptyd.json"),
	}
}

// runtimeTools are the runtime's own directories of programs: ripgrep, and on Windows MinGit, and
// node once it is installed.
func (n *Native) runtimeTools() []string {
	dirs := []string{n.paths.RuntimeBin}
	if runtime.GOOS == "windows" {
		dirs = append(dirs, filepath.Join(n.paths.RuntimeGit, "cmd"))
	}
	if exists(n.paths.RuntimeNode) {
		node := n.paths.RuntimeNode
		if runtime.GOOS != "windows" {
			node = filepath.Join(node, "bin")
		}
		dirs = append(dirs, node)
	}
	return dirs
}

// bundledApp is the prebuilt Mini App shipped next to the launcher, or an empty string when this
// build was not packaged with one — a `go build` in the source tree, most often.
func bundledApp() string {
	exe, err := os.Executable()
	if err != nil {
		return ""
	}
	candidates := []string{filepath.Join(filepath.Dir(exe), "miniapp-dist")}
	if app, ok := bundleRoot(exe); ok {
		candidates = append(candidates, filepath.Join(app, "Contents", "Resources", "miniapp-dist"))
	}
	for _, dir := range candidates {
		if exists(filepath.Join(dir, "index.html")) {
			return dir
		}
	}
	return ""
}

// ensureApp makes sure something will serve /app. The checkout carries no built bundle — it is not
// in git — so it is either the one packaged with the launcher, or one built by node. Where there is
// neither, node is fetched: an installation that reaches this point has been promised a working app
// by one binary, and 58 MB is the honest price of keeping that promise.
func (n *Native) ensureApp(ctx context.Context) error {
	if exists(filepath.Join(n.paths.Bot, "miniapp", "dist", "index.html")) || bundledApp() != "" {
		return nil
	}
	if _, err := exec.LookPath("npm"); err == nil {
		return nil
	}
	if exists(n.paths.RuntimeNode) {
		return nil
	}
	n.log("this build carries no prebuilt app and there is no node to build one; fetching node")
	return n.InstallExtra(ctx, "node")
}

// nativeReadyTimeout is shorter than the Docker one: there is no image to pull and no virtual
// machine to wake, and the environment was already built before the supervisor was started.
const nativeReadyTimeout = 90 * time.Second

// Stop ends the three processes. Native mode does not leave the agent running behind a closed launcher,
// and that is deliberate rather than a setting: a container is visible in `docker ps` and has a
// restart policy of its own, while a supervisor started from here is an ordinary process with
// nothing above it and no window to say it is there. An agent the operator cannot see is one they
// cannot stop. A run in flight is not lost — the supervisor gives the bot 25 seconds to drain, the
// run is snapshotted, and it resumes on the next start.
//
// The supervisor goes first, so the agent detaches from its terminals and browsers cleanly and
// records them as ended rather than finding a daemon gone under it; then the desktop daemon, which
// ends any lease and lets go of every key and button it holds; then the user browser daemon, which
// lets go of the operator's Chrome and closes nothing in it; then the browser daemon, which closes
// every browser; then the terminal daemon, which ends every host terminal; then the key proxy,
// which the agent needed until it stopped. The public address goes before all of them, and the guest
// door right after the supervisor, front first, so a stranger is refused at the door rather than left
// waiting behind it.
func (n *Native) Stop(ctx context.Context) {
	n.tunnels().Stop(ctx)
	for _, c := range []child{n.supervisor, n.guestFront, n.guestDoor, n.deskd, n.browserdUser, n.browserd, n.ptyd, n.keyproxy} {
		if c != nil {
			c.Stop(ctx)
		}
	}
	// All three are forgotten rather than kept for the next Start. A Process reads its environment
	// once, when it is built, while APIPort and WaitReadyNative read the env file every time: a stop,
	// an edit to the ports and a start would otherwise bring the old ports back up and then wait on
	// the new ones, which is a launcher hanging on a port nothing is serving.
	n.supervisor, n.keyproxy, n.ptyd, n.browserd, n.browserdUser, n.deskd = nil, nil, nil, nil, nil, nil
	n.guestDoor, n.guestFront = nil, nil
}

// Running counts what is answering rather than what this process started. A `status` from a second
// terminal has no children of its own and would otherwise report an installation that is plainly
// serving the app as nothing running at all — which is the question the operator was asking.
func (n *Native) Running() int {
	count := 0
	if n.SupervisorReachable() {
		count++
	}
	settings := readEnv(readFile(n.paths.Env))
	for _, port := range []string{parsePort(settings["API_PORT"], "8765"), parsePort(settings["KEYPROXY_PORT"], defaultKeyproxyPort)} {
		if portAnswers(port) {
			count++
		}
	}
	for _, run := range []string{ptydRunDir(n.paths), browserdRunDir(n.paths), browserdUserRunDir(n.paths), deskdRunDir(n.paths)} {
		if ptydAnswers(run) {
			count++
		}
	}
	return count
}

// portAnswers reports whether something is listening on a loopback port. It is a connection and not
// a request: what is on the other end says what it is in its own log, and the launcher only needs to
// know that it is there.
func portAnswers(port string) bool {
	return loopbackAnswers("127.0.0.1:"+port, time.Second)
}

// Apply asks the supervisor to take the change in the checkout — it preflights the commit on a
// detached copy of itself and re-execs the bot only if that passes. The launcher deliberately does
// not stop and start the process instead: that would put the change live with nothing having looked
// at it, which is the difference between applying a change and merely restarting.
func (n *Native) Apply(ctx context.Context, reason string) (string, error) {
	return n.RunPython(ctx, "-m", "daedalus", "self", "restart", "--reason", reason)
}

// RunPython runs a command of the installation's own — minting a pairing link, asking the supervisor
// for something — in the environment the bot itself runs in.
func (n *Native) RunPython(ctx context.Context, args ...string) (string, error) {
	cmd := exec.CommandContext(ctx, n.venvPython(), args...)
	cmd.Dir = n.paths.Bot
	base := append(pythonUTF8(environWithout("PATH", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")), "PATH="+n.searchPath())
	cmd.Env = botEnv(n.paths, supervisorEnv(n.paths, base, readEnv(readFile(n.paths.Env))))
	out, err := runCmd(cmd)
	return strings.TrimSpace(out), err
}

// botEnv adds the names the agent reads its own settings under. The supervisor translates its
// DAEDALUS_* variables into these before it starts the bot, so a command the launcher runs for the
// installation — minting a pairing link, asking for a restart — has to be given the same pair of
// spellings, or it reads the defaults of a container that is not there and finds no database and no
// supervisor to talk to.
func botEnv(p Paths, env []string) []string {
	out := append([]string(nil), env...)
	out = append(out,
		"STATE_DIR="+p.State,
		"WORKSPACES_DIR="+p.Workspaces,
		"BOT_REPO_DIR="+p.Bot,
	)
	// The same rule the supervisor is started with: a command pointed at a socket the supervisor
	// does not listen on reads the defaults of a container that is not here.
	if supervisorOverTCP(p, runtime.GOOS) {
		out = append(out, "SUPERVISOR_TCP="+envValue(env, "DAEDALUS_SUPERVISOR_TCP"))
	} else {
		out = append(out, "SUPERVISOR_SOCKET="+envValue(env, "DAEDALUS_SUPERVISOR_SOCKET"))
	}
	return out
}

// envValue reads one name back out of an environment that has already been built.
func envValue(env []string, name string) string {
	for i := len(env) - 1; i >= 0; i-- {
		if key, value, _ := strings.Cut(env[i], "="); key == name {
			return value
		}
	}
	return ""
}

// SupervisorReachable reports whether the supervisor is listening, which is what the status page
// needs to know before it offers a button that talks to it.
func (n *Native) SupervisorReachable() bool {
	if supervisorOverTCP(n.paths, runtime.GOOS) {
		port := parsePort(readEnv(readFile(n.paths.Env))["DAEDALUS_SUPERVISOR_PORT"], defaultSupervisorPort)
		return loopbackAnswers("127.0.0.1:"+port, 2*time.Second)
	}
	// Dialled, not stat'ed: a supervisor that was killed leaves the socket file behind, and a status
	// page that reads the file offers buttons that talk to nothing.
	conn, err := net.DialTimeout("unix", n.paths.SupervisorSocket, 2*time.Second)
	if err != nil {
		return false
	}
	conn.Close()
	return true
}

// InstallExtra fetches one of the optional pieces: node, for the four skills that shell out to npx
// and for rebuilding the Mini App, the browsers the agent and the browser skills drive, or the engine that
// recognises speech on this machine, or SearXNG for web search. None of them is part of a first run, because an
// installation that never uses them should never pay for them.
func (n *Native) InstallExtra(ctx context.Context, name string) error {
	switch name {
	case "node":
		d, err := pick(nodeDownloads, runtime.GOOS, runtime.GOARCH)
		if err != nil {
			return fmt.Errorf("node: %w", err)
		}
		_, err = installTool(ctx, n.paths, d, n.paths.RuntimeNode, n.log)
		return err
	case "browser":
		// Playwright checks and unpacks its own browsers, so there is no second table for them here;
		// what this decides is where they land, which is inside the installation's folder. Both of
		// its Chromium builds: the full one the browser daemon runs, and the headless shell the
		// browser skills drive, which Playwright's headless launch looks for and will not do without.
		n.log("installing the browsers (about 320 MB to download, 650 MB on disk)")
		cmd := exec.CommandContext(ctx, uvBinary(n.paths), "run", "--frozen", "--extra", "browser", "python", "-m", "playwright", "install", "chromium")
		cmd.Dir = n.paths.Bot
		cmd.Env = append(n.runtimeEnv(), "PLAYWRIGHT_BROWSERS_PATH="+n.paths.RuntimeBrowsers)
		if out, err := runCmd(cmd); err != nil {
			return fmt.Errorf("the browser could not be installed: %s", strings.TrimSpace(out))
		}
		return nil
	case "speech":
		return n.InstallSpeech(ctx)
	case "searxng":
		// The agent's own installer, run from a terminal: the same download, digest check and
		// environment as the Components page, and the running supervisor starts it once it is in.
		n.log("installing SearXNG (about 40 MB to download)")
		if out, err := n.RunPython(ctx, "-m", "daedalus", "components", "install", "searxng"); err != nil {
			return fmt.Errorf("SearXNG could not be installed: %s", out)
		}
		return nil
	default:
		return fmt.Errorf("no such runtime extra: %s (node, browser, speech, searxng)", name)
	}
}

// NativePorts is what the installation occupies on the loopback interface, for the status page.
func NativePorts(p Paths) string {
	settings := readEnv(readFile(p.Env))
	ports := []string{"app " + APIPort(p), "key proxy " + parsePort(settings["KEYPROXY_PORT"], defaultKeyproxyPort)}
	if runtime.GOOS == "windows" {
		ports = append(ports, "supervisor "+parsePort(settings["DAEDALUS_SUPERVISOR_PORT"], defaultSupervisorPort))
	}
	if services := strings.TrimSpace(settings["SERVICES_PORT_RANGE"]); services != "" {
		ports = append(ports, "services "+services)
	}
	return strings.Join(ports, ", ")
}

// dependencyDigest is the same digest the supervisor writes into the environment: the two files
// that declare what must be installed, hashed together, in the same order and with a missing file
// counting as empty. Matching it is what lets a first start skip a sync the launcher already did.
func dependencyDigest(repo string) (string, error) {
	digest := sha256.New()
	for _, name := range []string{"uv.lock", "pyproject.toml"} {
		body, err := os.ReadFile(filepath.Join(repo, name))
		if err != nil && !os.IsNotExist(err) {
			return "", err
		}
		digest.Write(body)
	}
	return hex.EncodeToString(digest.Sum(nil)), nil
}

// pidOf is used by the tests and by the status line: the pid of a running child, or zero.
func (pr *Process) pidOf() int {
	pr.mu.Lock()
	defer pr.mu.Unlock()
	if pr.cmd == nil || pr.cmd.Process == nil {
		return 0
	}
	return pr.cmd.Process.Pid
}

// parsePort is a small guard on a port read out of an env file: anything that is not a port is not
// used, because a process told to listen on nonsense listens nowhere and says nothing.
func parsePort(value, fallback string) string {
	n, err := strconv.Atoi(strings.TrimSpace(value))
	if err != nil || n < 1 || n > 65535 {
		return fallback
	}
	return strings.TrimSpace(value)
}

// newBootID is a fresh random id for one start of the supervisor.
func newBootID() string {
	b := make([]byte, 16)
	if _, err := rand.Read(b); err != nil {
		return fmt.Sprintf("t%d", time.Now().UnixNano())
	}
	return hex.EncodeToString(b)
}

// prepareUpdate fetches the published checkouts and builds the environment they declare beside the
// one in use, in a staging folder inside the runtime: the data folder is not touched, and the
// running agent keeps its interpreter. The move applies the same archives afterwards. withApp builds
// the app of the fetched main as well (appbuild.go): update asks for it, because its move is made by
// this same process. An upgrade's prepare does not — the move at its end is made by the next
// launcher, which fetches again and never sees what this one built, so a build here would be
// minutes of work thrown away and one more way for the upgrade to be refused.
func (a *App) prepareUpdate(ctx context.Context, withApp bool) error {
	a.codeStep("download")
	archives, err := FetchRepos(ctx, a.paths)
	if err != nil {
		return err
	}
	return a.prepareFrom(ctx, archives, "", withApp)
}

// prepareFrom is prepareUpdate for archives already in hand: what was fetched, or the release's own
// code the installation carries. what is how the move's commit names the tree ("" for the published
// main).
func (a *App) prepareFrom(ctx context.Context, archives map[string][]byte, what string, withApp bool) error {
	staging, err := os.MkdirTemp(a.paths.Runtime, "staging-")
	if err != nil {
		if err := os.MkdirAll(a.paths.Runtime, 0o755); err != nil {
			return err
		}
		if staging, err = os.MkdirTemp(a.paths.Runtime, "staging-"); err != nil {
			return err
		}
	}
	defer os.RemoveAll(staging)
	for name, archive := range archives {
		if err := unpackTarball(archive, filepath.Join(staging, name)); err != nil {
			return err
		}
	}
	if _, ok := archives["daedalus"]; ok {
		if err := a.native.EnsureTools(ctx); err != nil {
			return err
		}
		a.codeStep("environment")
		env, err := a.native.prepareEnv(ctx, filepath.Join(staging, "daedalus"))
		if err != nil {
			return err
		}
		a.log("the next version's environment is ready: %s", env)
	}
	// A move to main has no prebuilt app to go with it, so its app is built here, from the same tree
	// and before anything is stopped (appbuild.go). A release's own code has its build in the
	// release, and a catch-up moves to that.
	built := ""
	if archive, ok := archives["daedalus"]; ok && withApp && what == "" {
		commit, _ := archiveMark(archive)
		a.codeStep("app")
		if built, err = a.native.buildApp(ctx, filepath.Join(staging, "daedalus"), commit); err != nil {
			return fmt.Errorf("the app of the next version could not be built: %w", err)
		}
	}
	a.mu.Lock()
	a.fetched, a.fetchedWhat, a.fetchedApp = archives, what, built
	a.mu.Unlock()
	return nil
}
