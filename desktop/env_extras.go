package main

// The optional extras an installation added to its environment, carried into every environment built
// after it.
//
// An environment is built per dependency lock (envDir), so an update that moves the lock builds a new
// one, and it was built with the lock's core set only. The speech engine and the browser's bindings
// are synced into the environment in use, by the app's Components page or by `install`, and nothing
// recorded that they had been: after the update to the release that added the Agent SDK to the lock,
// a Windows installation's voice notes failed with "local speech recognition needs the speech extra"
// although the operator had installed it, because it stayed behind in the previous environment.
//
// What an installation has is read off its environments rather than kept in a list that every
// installer would have to remember to write: an extra counts as installed when its distribution is in
// any environment the installation still has, or was seen there before (the record outlives the
// pruning of old environments).

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
)

// envExtras maps an extra of pyproject.toml to a distribution that is in an environment only when the
// extra was installed into it.
var envExtras = map[string]string{
	"browser":   "playwright",
	SpeechExtra: "sherpa_onnx",
}

// extrasRecord is where the extras seen in an installation's environments are remembered.
func extrasRecord(p Paths) string { return filepath.Join(p.Runtime, "extras") }

// envHasExtra reports whether the extra's distribution is installed in the environment at dir: under
// Lib\site-packages on Windows, lib/python3.x/site-packages elsewhere.
func envHasExtra(dir, extra string) bool {
	dist, ok := envExtras[extra]
	if !ok {
		return false
	}
	for _, pattern := range []string{
		filepath.Join(dir, "Lib", "site-packages", dist+"-*.dist-info"),
		filepath.Join(dir, "lib", "python3*", "site-packages", dist+"-*.dist-info"),
	} {
		if found, _ := filepath.Glob(pattern); len(found) > 0 {
			return true
		}
	}
	return false
}

// installedExtras is every extra this installation has had in any of its environments, sorted, and
// written back to the record so that the answer survives the environment that held it.
func installedExtras(p Paths) []string {
	seen := map[string]bool{}
	for _, name := range strings.Fields(readFile(extrasRecord(p))) {
		if _, known := envExtras[name]; known {
			seen[name] = true
		}
	}
	dirs, _ := filepath.Glob(filepath.Join(p.RuntimeEnvs, "*"))
	if p.RuntimeVenv != "" {
		dirs = append(dirs, p.RuntimeVenv)
	}
	for extra := range envExtras {
		for _, dir := range dirs {
			if !seen[extra] && envHasExtra(dir, extra) {
				seen[extra] = true
			}
		}
	}
	out := make([]string, 0, len(seen))
	for name := range seen {
		out = append(out, name)
	}
	sort.Strings(out)
	if len(out) > 0 && strings.Join(strings.Fields(readFile(extrasRecord(p))), "\n") != strings.Join(out, "\n") {
		if err := os.MkdirAll(p.Runtime, 0o755); err == nil {
			_ = os.WriteFile(extrasRecord(p), []byte(strings.Join(out, "\n")+"\n"), 0o644)
		}
	}
	return out
}

// missingExtras is the installed extras the environment at dir does not hold.
func missingExtras(dir string, extras []string) []string {
	var out []string
	for _, extra := range extras {
		if !envHasExtra(dir, extra) {
			out = append(out, extra)
		}
	}
	return out
}

// extraArgs is the uv arguments that ask for the extras.
func extraArgs(extras []string) []string {
	var out []string
	for _, extra := range extras {
		out = append(out, "--extra", extra)
	}
	return out
}

// carryExtras syncs the installed extras the environment at dir lacks into it, from the tree at
// project. A failure is logged and does not stop the start: the agent runs without the extra, says so
// where it is used, and the Components page installs it again; an environment held back for a missing
// extra would be an installation that does not start because the network is down.
func (n *Native) carryExtras(ctx context.Context, project, dir string, extras []string, sealed bool) {
	missing := missingExtras(dir, extras)
	if len(missing) == 0 {
		return
	}
	n.log("adding the extras this installation had to the environment: %s", strings.Join(missing, ", "))
	args := []string{"sync", "--frozen", "--inexact"}
	if sealed {
		// The environment of a staged release: its project pointer is made by the start that switches to it.
		args = append(args, "--no-install-local")
	}
	cmd := exec.CommandContext(ctx, uvBinary(n.paths), append(args, extraArgs(missing)...)...)
	cmd.Dir = project
	cmd.Env = n.runtimeEnv()
	for i, kv := range cmd.Env {
		if strings.HasPrefix(kv, "UV_PROJECT_ENVIRONMENT=") {
			cmd.Env[i] = "UV_PROJECT_ENVIRONMENT=" + dir
		}
	}
	if out, err := runCmd(cmd); err != nil {
		n.log("the extras could not be added (%s); the Components page installs them again", lastLine(out))
	}
}
