package main

// The app built from the code an update moves to.
//
// A native installation serves the prebuilt app its release carries (bundledApp), which the
// supervisor puts in the checkout's miniapp/dist whenever the launcher hands it over
// (appBundleEnv). That build is the release's: put over a checkout moved on to a later main, it is
// the old app over the new host, and every call the new app would have made and the old one does
// not know — or the other way round, every call the old app makes to an endpoint the new host
// renamed — fails. The move to main is the one move that has no prebuilt app to go with it, so the
// update builds one from the same tree, with the runtime's own Node, before anything is stopped:
// a build that fails is an update refused with nothing changed and the running version left
// running. The move then puts the build in the checkout, stamped with the commit it was built
// from, and the start that follows keeps it rather than handing the release's over it.

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
)

// builtFromStamp is the file in miniapp/dist that names the published commit the build was made
// from. Only a launcher's build has it: the release's bundle carries the supervisor's own stamp
// (.daedalus-baked-index) instead, and a build the agent made of its own work carries this one over
// from the build it replaced (launcher/supervisor.py, install_from_candidate).
const builtFromStamp = ".daedalus-built-from"

// appNext is where a built app waits between the prepare and the move: in the runtime, outside the
// data folder, which nothing may write into before the data is protected.
func appNext(p Paths) string { return filepath.Join(p.Runtime, "app-next") }

// buildApp builds the app in tree — an unpacked archive in the prepare's staging folder — and moves
// the result to appNext, stamped with commit. It answers "" with no error for a tree that has no app
// to build, which is what the tests' fixture trees are.
func (n *Native) buildApp(ctx context.Context, tree, commit string) (string, error) {
	miniapp := filepath.Join(tree, "miniapp")
	if !exists(filepath.Join(miniapp, "package.json")) {
		return "", nil
	}
	npm, err := n.npm(ctx)
	if err != nil {
		return "", fmt.Errorf("node, which builds the app, could not be installed: %w", err)
	}
	n.log("building the app of %s with the runtime's node; this takes a few minutes", shortCommit(commit))
	// npm keeps its cache inside the installation, as uv does: left to itself it fills ~/.npm, which
	// nothing the installation owns would ever clean, and which outlives an uninstall.
	env := append(n.runtimeEnv(), "npm_config_cache="+filepath.Join(n.paths.Runtime, "cache", "npm"), "npm_config_update_notifier=false", "npm_config_fund=false")
	for _, step := range [][]string{{"ci", "--no-audit", "--no-fund"}, {"run", "build"}} {
		// npm.cmd is a batch file, started through cmd.exe as hostprobe.go starts the CLIs' own .cmd
		// shims, rather than handed to CreateProcess as if it were a program.
		cmd := exec.CommandContext(ctx, npm, step...)
		if runtime.GOOS == "windows" {
			cmd = exec.CommandContext(ctx, "cmd.exe", append([]string{"/c", npm}, step...)...)
		}
		cmd.Dir = miniapp
		cmd.Env = env
		out, err := cmd.CombinedOutput()
		if err != nil {
			return "", fmt.Errorf("npm %s failed (%v): %s", strings.Join(step, " "), err, tailLines(string(out), 12))
		}
	}
	dist := filepath.Join(miniapp, "dist")
	if !exists(filepath.Join(dist, "index.html")) {
		return "", fmt.Errorf("npm run build finished without writing %s", filepath.Join("miniapp", "dist", "index.html"))
	}
	if err := os.WriteFile(filepath.Join(dist, builtFromStamp), []byte(commit+"\n"), 0o644); err != nil {
		return "", err
	}
	next := appNext(n.paths)
	if err := os.RemoveAll(next); err != nil {
		return "", err
	}
	// The staging folder is in the runtime as well, so this is a rename on one filesystem.
	if err := os.Rename(dist, next); err != nil {
		return "", err
	}
	return next, nil
}

// npm is the runtime's own npm, fetched with its Node when the runtime has none yet. The machine's
// npm is not used even when there is one: its version is whatever the operator happens to have,
// and the build has to be the same build on every machine. On Windows npm is npm.cmd, beside
// node.exe at the top of the folder; elsewhere it is in bin/.
func (n *Native) npm(ctx context.Context) (string, error) {
	if !exists(n.paths.RuntimeNode) {
		n.log("the runtime has no node yet; fetching it to build the app")
		if err := n.InstallExtra(ctx, "node"); err != nil {
			return "", err
		}
	}
	if runtime.GOOS == "windows" {
		return filepath.Join(n.paths.RuntimeNode, "npm.cmd"), nil
	}
	return filepath.Join(n.paths.RuntimeNode, "bin", "npm"), nil
}

// installBuiltApp puts a build from appNext in the checkout's miniapp/dist. It is copied rather than
// renamed, because the runtime and the data folder may be on different filesystems, into a folder
// beside dist first, so a copy that fails half-way leaves the previous build serving; the previous
// build goes only once the new one is in its place.
func installBuiltApp(bot, built string) error {
	miniapp := filepath.Join(bot, "miniapp")
	target := filepath.Join(miniapp, "dist")
	stage := filepath.Join(miniapp, ".dist-next-launcher")
	previous := filepath.Join(miniapp, ".dist-previous-launcher")
	for _, dir := range []string{stage, previous} {
		if err := os.RemoveAll(dir); err != nil {
			return err
		}
	}
	if err := copyTree(built, stage); err != nil {
		_ = os.RemoveAll(stage)
		return err
	}
	if exists(target) {
		if err := os.Rename(target, previous); err != nil {
			_ = os.RemoveAll(stage)
			return err
		}
	}
	if err := os.Rename(stage, target); err != nil {
		if exists(previous) {
			_ = os.Rename(previous, target)
		}
		_ = os.RemoveAll(stage)
		return err
	}
	return os.RemoveAll(previous)
}

// ownAppBuild says that the checkout's app was built from the very commit the checkout was last
// moved to: the launcher's build of main, or the agent's build of its own work on top of it. Only
// then is the release's bundle kept away from it; a stamp that names another commit is a build the
// code has since moved on from, and the release's bundle is no worse a guess than that.
func ownAppBuild(bot string, checkout codeMark) bool {
	if checkout.Commit == "" {
		return false
	}
	dist := filepath.Join(bot, "miniapp", "dist")
	if !exists(filepath.Join(dist, "index.html")) {
		return false
	}
	return sameCommit(strings.TrimSpace(readFile(filepath.Join(dist, builtFromStamp))), checkout.Commit)
}

// tailLines is the end of a tool's output, which is where npm says what went wrong.
func tailLines(out string, count int) string {
	lines := strings.Split(strings.TrimRight(out, "\n"), "\n")
	if len(lines) > count {
		lines = lines[len(lines)-count:]
	}
	return strings.TrimSpace(strings.Join(lines, "\n"))
}
