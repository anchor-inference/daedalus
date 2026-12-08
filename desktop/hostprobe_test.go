package main

import (
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func requestWith(headers map[string]string) probeRequest {
	h := http.Header{}
	for name, value := range headers {
		h.Set(name, value)
	}
	return probeRequest{headers: h}
}

func TestTheClaudeProfileComesFromTheRequestHeaders(t *testing.T) {
	fields, err := claudeProfile(requestWith(map[string]string{
		"User-Agent":                  "claude-cli/2.1.339 (external, sdk-cli)",
		"X-Stainless-Package-Version": "0.128.0",
		"X-Stainless-Runtime-Version": "v26.12.1",
		"X-Stainless-OS":              "MacOS",
		"X-Stainless-Arch":            "arm64",
		"Anthropic-Beta":              "claude-code-20250219,oauth-2025-04-20",
	}))
	if err != nil {
		t.Fatal(err)
	}
	want := map[string]string{
		"version": "2.1.339", "stainless_package_version": "0.128.0", "stainless_runtime_version": "v26.12.1",
		"stainless_os": "MacOS", "stainless_arch": "arm64", "betas": "claude-code-20250219,oauth-2025-04-20",
	}
	for name, value := range want {
		if fields[name] != value {
			t.Errorf("%s is %q, not %q", name, fields[name], value)
		}
	}
}

func TestTheCodexProfileComesFromTheRequestHeaders(t *testing.T) {
	fields, err := codexProfile(requestWith(map[string]string{
		"Originator": "codex_exec",
		"User-Agent": "codex_exec/0.167.0 (Mac OS X 15.2; arm64) xterm-256color (codex_exec; 0.167.0)",
	}))
	if err != nil {
		t.Fatal(err)
	}
	if fields["version"] != "0.167.0" || fields["originator"] != "codex_exec" || fields["platform"] != "(Mac OS X 15.2; arm64)" || fields["terminal"] != "xterm-256color" {
		t.Fatalf("unexpected profile: %#v", fields)
	}
}

// The live measurement is opt-in: it runs the operator's installed CLIs with a fake token, which is
// safe, but a CI machine has no CLIs and no reason to spend a second on them.
func TestTheHostProbeMeasuresInstalledCLIs(t *testing.T) {
	if os.Getenv("DAEDALUS_HOST_PROBE_TEST") == "" {
		t.Skip("set DAEDALUS_HOST_PROBE_TEST=1 to run the installed CLIs")
	}
	if binary, err := findCLI("claude"); err == nil {
		fields, err := probeClaude(binary)
		if err != nil {
			t.Fatalf("Claude: %v", err)
		}
		if fields["version"] == "" || fields["betas"] == "" {
			t.Fatalf("Claude profile is incomplete: %#v", fields)
		}
	}
	if binary, err := findCLI("codex"); err == nil {
		fields, err := probeCodex(binary)
		if err != nil {
			t.Fatalf("Codex: %v", err)
		}
		if fields["version"] == "" || fields["originator"] == "" {
			t.Fatalf("Codex profile is incomplete: %#v", fields)
		}
	}
}

func TestTheHostProbeDirectoryIsMadeBesideTheCheckouts(t *testing.T) {
	dir := t.TempDir()
	paths, err := NewPaths(dir)
	if err != nil {
		t.Fatal(err)
	}
	if err := paths.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	if got, want := strings.TrimSuffix(paths.HostProbe, string(filepath.Separator)), filepath.Join(dir, "daedalus-host-probe"); got != want {
		t.Fatalf("the host probe writes to %s, not %s", got, want)
	}
	if info, err := os.Stat(paths.HostProbe); err != nil || !info.IsDir() {
		t.Fatalf("the host probe directory is not there: %v %v", info, err)
	}
}

func TestTheHostProbeWritesTheSchemaTheKeyProxyReads(t *testing.T) {
	dir := t.TempDir()
	h := &hostProbe{paths: Paths{HostProbe: dir}, logf: t.Logf}
	fields := map[string]string{"version": "2.1.339", "stainless_package_version": "0.128.0", "stainless_runtime_version": "v26.12.1", "stainless_os": "MacOS", "stainless_arch": "arm64", "betas": "oauth-2025-04-20"}
	if err := h.write("claude", fields); err != nil {
		t.Fatal(err)
	}
	body, err := os.ReadFile(filepath.Join(dir, "claude.json"))
	if err != nil {
		t.Fatal(err)
	}
	var profile probeProfile
	if err := json.Unmarshal(body, &profile); err != nil {
		t.Fatal(err)
	}
	if profile.Schema != 1 || profile.Client != "claude" || profile.Source != "host-probe" || profile.Fields["version"] != "2.1.339" {
		t.Fatalf("unexpected profile: %#v", profile)
	}
}
