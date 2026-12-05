package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// installerChoices are the listings both installers are given and the tag each must choose: the one
// the launcher's own check would offer an older launcher (release.go, offeredTo) — the highest
// version by semver precedence, a suffixed tag included, among releases that are neither drafts nor
// flagged prerelease — whatever order the listing and its keys are in.
func installerChoices() []struct{ name, listing, want string } {
	githubOrder := `[
  {"url": "x", "author": {"login": "a", "id": 1}, "node_id": "n", "tag_name": "desktop-v0.12.1", "draft": false, "prerelease": false,
   "body": "notes mention \"tag_name\": \"desktop-v9.9.9\", in text", "assets": [{"name": "a.zip", "state": "uploaded"}]},
  {"url": "y", "author": {"login": "a"}, "tag_name": "desktop-v0.13.0", "draft": false, "prerelease": false, "assets": []},
  {"url": "z", "author": {"login": "a"}, "tag_name": "desktop-v0.17.0", "draft": true, "prerelease": false, "assets": []},
  {"url": "w", "author": {"login": "a"}, "tag_name": "desktop-v0.15.0", "draft": false, "prerelease": true, "assets": []},
  {"url": "v", "author": {"login": "a"}, "tag_name": "desktop-v0.14.0-rc1", "draft": false, "prerelease": false, "assets": []},
  {"url": "u", "author": {"login": "a"}, "tag_name": "desktop-v0.9.10", "draft": false, "prerelease": false, "assets": []}
]`
	listing := func(releases ...map[string]any) string {
		body, _ := json.Marshal(releases)
		return string(body)
	}
	full := func(tag string) map[string]any {
		return map[string]any{"tag_name": tag, "draft": false, "prerelease": false}
	}
	flagged := func(tag string) map[string]any {
		return map[string]any{"prerelease": true, "tag_name": tag, "draft": false}
	}
	draft := func(tag string) map[string]any {
		return map[string]any{"draft": true, "prerelease": false, "tag_name": tag}
	}
	return []struct{ name, listing, want string }{
		{"GitHub's own order, with text that looks like a tag", githubOrder, "desktop-v0.14.0-rc1"},
		{"keys sorted, versions compared as numbers", listing(flagged("desktop-v0.14.0"), full("desktop-v0.13.0"), full("desktop-v0.13.10"), full("desktop-v0.13.9")), "desktop-v0.13.10"},
		// A number with a leading zero is not a version to the launcher (parseVersion), so it is not
		// one to the installers either: otherwise they would put in place a release the launcher's own
		// check then never recognises, and every later offer would be compared against nothing.
		{"a leading zero is not a version", listing(full("desktop-v01.0.0"), full("desktop-v0.13.00"), full("desktop-v0.13.1")), "desktop-v0.13.1"},
		{"nor in a pre-release, nor build metadata", listing(full("desktop-v1.0.0-rc.01"), full("desktop-v1.0.0+build.1"), full("desktop-v1.0.0-rc.1+b"), full("desktop-v1.0.0-"), full("desktop-v0.25.0")), "desktop-v0.25.0"},
		{"a candidate is newer than the stable release before it", listing(full("desktop-v0.25.0"), full("desktop-v1.0.0-rc.1")), "desktop-v1.0.0-rc.1"},
		{"rc.2 is newer than rc.1", listing(full("desktop-v1.0.0-rc.1"), full("desktop-v1.0.0-rc.2"), full("desktop-v0.25.0")), "desktop-v1.0.0-rc.2"},
		{"rc.10 is newer than rc.2", listing(full("desktop-v1.0.0-rc.2"), full("desktop-v1.0.0-rc.10"), full("desktop-v1.0.0-rc.9")), "desktop-v1.0.0-rc.10"},
		{"the final is newer than every candidate of it", listing(full("desktop-v1.0.0-rc.10"), full("desktop-v1.0.0"), full("desktop-v1.0.0-rc.2")), "desktop-v1.0.0"},
		{"a flagged pre-release is skipped", listing(flagged("desktop-v1.0.0-rc.2"), full("desktop-v1.0.0-rc.1"), full("desktop-v0.25.0")), "desktop-v1.0.0-rc.1"},
		{"a plain tag flagged pre-release is skipped too", listing(flagged("desktop-v1.0.0"), full("desktop-v1.0.0-rc.1")), "desktop-v1.0.0-rc.1"},
		{"a draft is skipped", listing(draft("desktop-v1.0.0"), draft("desktop-v1.0.0-rc.2"), full("desktop-v1.0.0-rc.1")), "desktop-v1.0.0-rc.1"},
		// Numbers below words, words byte by byte, and an identifier that looks like a number to awk
		// ("1e5") still compared as a word.
		{"numbers sort below words", listing(full("desktop-v1.0.0-rc"), full("desktop-v1.0.0-1")), "desktop-v1.0.0-rc"},
		{"words compare byte by byte", listing(full("desktop-v1.0.0-beta"), full("desktop-v1.0.0-Zeta"), full("desktop-v1.0.0-alpha")), "desktop-v1.0.0-beta"},
		{"an identifier like 1e5 is a word", listing(full("desktop-v1.0.0-1e5"), full("desktop-v1.0.0-2e1")), "desktop-v1.0.0-2e1"},
		{"a longer pre-release is newer when the rest is equal", listing(full("desktop-v1.0.0-rc.1.1"), full("desktop-v1.0.0-rc.1")), "desktop-v1.0.0-rc.1.1"},
	}
}

// The choice against a listing served on loopback, with DAEDALUS_CHOOSE_ONLY, which stops before
// anything is downloaded; under every awk on this machine, since the script runs under whichever one
// the system has (gawk, mawk, the one-true-awk of macOS, busybox).
func TestTheInstallerPicksTheReleaseTheLauncherWould(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("install.sh is for macOS and Linux")
	}
	if _, err := exec.LookPath("curl"); err != nil {
		t.Skip("no curl")
	}
	awks := map[string]string{"the system's": ""}
	for _, name := range []string{"gawk", "mawk", "nawk", "original-awk", "busybox"} {
		path, err := exec.LookPath(name)
		if err != nil {
			continue
		}
		shim := t.TempDir()
		run := `exec "` + path + `" "$@"`
		if name == "busybox" {
			run = `exec "` + path + `" awk "$@"`
		}
		os.WriteFile(filepath.Join(shim, "awk"), []byte("#!/bin/sh\n"+run+"\n"), 0o755)
		awks[name] = shim
	}
	for _, c := range installerChoices() {
		for awk, shim := range awks {
			t.Run(c.name+" ("+awk+" awk)", func(t *testing.T) {
				server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
					if r.URL.Path == "/releases" {
						w.Write([]byte(c.listing))
						return
					}
					http.NotFound(w, r)
				}))
				defer server.Close()
				cmd := exec.Command("sh", "install.sh")
				cmd.Env = append(os.Environ(), "DAEDALUS_CHOOSE_ONLY=1", "DAEDALUS_RELEASES_API="+server.URL,
					"DAEDALUS_DOWNLOAD_BASE="+server.URL+"/download", "DAEDALUS_DIR="+filepath.Join(t.TempDir(), "Daedalus"))
				if shim != "" {
					cmd.Env = append(cmd.Env, "PATH="+shim+string(os.PathListSeparator)+os.Getenv("PATH"))
				}
				out, err := cmd.CombinedOutput()
				lines := strings.Split(strings.TrimSpace(string(out)), "\n")
				if chosen := lines[len(lines)-1]; err != nil || chosen != c.want {
					t.Fatalf("install.sh chose %q, want %q (%v)\n%s", chosen, c.want, err, out)
				}
			})
		}
	}
}
