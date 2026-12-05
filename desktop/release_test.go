package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestAReleaseTagIsAVersion(t *testing.T) {
	for _, c := range []struct {
		tag  string
		ok   bool
		pre  bool
		core [3]int
	}{
		{"desktop-v0.12.0", true, false, [3]int{0, 12, 0}},
		{"desktop-v1.0.0", true, false, [3]int{1, 0, 0}},
		{" desktop-v1.0.0\n", true, false, [3]int{1, 0, 0}},
		// The candidates: a launcher built from one of these tags must read its own version.
		{"desktop-v1.0.0-rc.1", true, true, [3]int{1, 0, 0}},
		{"desktop-v1.0.0-rc.10", true, true, [3]int{1, 0, 0}},
		{"desktop-v0.16.0-rc1", true, true, [3]int{0, 16, 0}},
		{"desktop-v1.0.0-preview", true, true, [3]int{1, 0, 0}},
		{"desktop-v1.0.0-beta.2.x-y", true, true, [3]int{1, 0, 0}},
		{"desktop-v1.0.0-0", true, true, [3]int{1, 0, 0}},
		{"desktop-v1.0", false, false, [3]int{}},
		{"desktop-v01.0.0", false, false, [3]int{}},
		{"v1.0.0", false, false, [3]int{}},
		{"1.0.0-rc.1", false, false, [3]int{}},
		{"dev", false, false, [3]int{}},
		{"dev-0123456789ab", false, false, [3]int{}},
		{"desktop-v1.0.0.1", false, false, [3]int{}},
		{"desktop-v1.-1.0", false, false, [3]int{}},
		{"desktop-v+1.0.0", false, false, [3]int{}},
		{"desktop-v1.0.0-", false, false, [3]int{}},
		{"desktop-v1.0.0-rc.", false, false, [3]int{}},
		{"desktop-v1.0.0-rc..1", false, false, [3]int{}},
		{"desktop-v1.0.0-rc.01", false, false, [3]int{}},
		{"desktop-v1.0.0-rc_1", false, false, [3]int{}},
		{"desktop-v1.0.0+build.5", false, false, [3]int{}},
		{"desktop-v1.0.0-rc.1+build.5", false, false, [3]int{}},
		{"desktop-v1.0.0-rc.1 daedalus@abc", false, false, [3]int{}},
	} {
		v := parseVersion(c.tag)
		if v.ok != c.ok {
			t.Errorf("%q: parsed %v, want %v", c.tag, v.ok, c.ok)
			continue
		}
		if v.ok && (v.prerelease() != c.pre || [3]int{v.major, v.minor, v.patch} != c.core) {
			t.Errorf("%q: read as %+v", c.tag, v)
		}
	}
}

// The order is semver's precedence, each pair older first.
func TestVersionsCompareBySemverPrecedence(t *testing.T) {
	for _, pair := range [][2]string{
		{"desktop-v0.12.9", "desktop-v0.13.0"},
		{"desktop-v0.99.99", "desktop-v1.0.0"},
		{"desktop-v0.26.0", "desktop-v1.0.0-rc.1"},
		{"desktop-v1.0.0-rc.1", "desktop-v1.0.0"},
		{"desktop-v1.0.0-rc.1", "desktop-v1.0.0-rc.2"},
		{"desktop-v1.0.0-rc.2", "desktop-v1.0.0-rc.10"},
		{"desktop-v1.0.0-rc.1", "desktop-v1.0.0-rc.1.1"},
		{"desktop-v1.0.0-1", "desktop-v1.0.0-rc"},
		{"desktop-v1.0.0-alpha", "desktop-v1.0.0-beta"},
		{"desktop-v1.0.0-beta.11", "desktop-v1.0.0-rc.1"},
		{"desktop-v1.0.0", "desktop-v1.0.1-rc.1"},
		{"desktop-v1.0.1-rc.1", "desktop-v1.0.1"},
	} {
		older, newer := parseVersion(pair[0]), parseVersion(pair[1])
		if !older.ok || !newer.ok {
			t.Fatalf("%v: not versions", pair)
		}
		if !newer.newerThan(older) || older.newerThan(newer) || newer.compare(older) != 1 || older.compare(newer) != -1 {
			t.Errorf("%s is not older than %s", pair[0], pair[1])
		}
	}
	for _, tag := range []string{"desktop-v0.12.0", "desktop-v1.0.0-rc.1"} {
		if parseVersion(tag).newerThan(parseVersion(tag)) || parseVersion(tag).compare(parseVersion(tag)) != 0 {
			t.Errorf("%s is newer than itself", tag)
		}
	}
}

// Who is offered what: every release GitHub does not flag as a pre-release, a suffixed tag
// included, when it is newer than the running launcher by semver precedence; the newest complete one
// wins. A flagged release is offered to nobody, a draft never.
func TestAnyUnflaggedNewerReleaseIsOffered(t *testing.T) {
	asset, err := platformAsset(runtime.GOOS, runtime.GOARCH)
	if err != nil {
		t.Skip(err)
	}
	complete := assetsFor(asset, "SHA256SUMS", signatureAsset)
	release := func(tag string) map[string]any {
		return map[string]any{"tag_name": tag, "prerelease": false, "assets": complete}
	}
	flagged := func(tag string) map[string]any {
		return map[string]any{"tag_name": tag, "prerelease": true, "assets": complete}
	}
	for _, c := range []struct {
		name     string
		running  string
		releases []map[string]any
		want     string
	}{
		{"a stable launcher is offered a candidate published as a full release", "desktop-v0.26.0",
			[]map[string]any{release("desktop-v1.0.0-rc.1"), release("desktop-v0.26.0")}, "desktop-v1.0.0-rc.1"},
		{"the candidate over an older stable release below it", "desktop-v0.25.0",
			[]map[string]any{release("desktop-v1.0.0-rc.1"), release("desktop-v0.25.1")}, "desktop-v1.0.0-rc.1"},
		{"a candidate flagged pre-release is offered to nobody", "desktop-v0.25.0",
			[]map[string]any{flagged("desktop-v1.0.0-rc.1"), release("desktop-v0.25.0")}, ""},
		{"a stable launcher still gets the stable release below a flagged candidate", "desktop-v0.25.0",
			[]map[string]any{flagged("desktop-v1.0.0-rc.1"), release("desktop-v0.25.1")}, "desktop-v0.25.1"},
		{"a candidate is offered the next candidate", "desktop-v1.0.0-rc.1",
			[]map[string]any{release("desktop-v1.0.0-rc.2"), release("desktop-v1.0.0-rc.1")}, "desktop-v1.0.0-rc.2"},
		{"rc.10 is after rc.9", "desktop-v1.0.0-rc.9",
			[]map[string]any{release("desktop-v1.0.0-rc.10"), release("desktop-v1.0.0-rc.2")}, "desktop-v1.0.0-rc.10"},
		{"a candidate is offered the final over a later candidate", "desktop-v1.0.0-rc.1",
			[]map[string]any{release("desktop-v1.0.0-rc.2"), release("desktop-v1.0.0")}, "desktop-v1.0.0"},
		{"and any release after the final, a candidate of another line too", "desktop-v1.0.0-rc.1",
			[]map[string]any{release("desktop-v1.1.0-rc.1"), release("desktop-v1.0.1"), release("desktop-v1.0.0")}, "desktop-v1.1.0-rc.1"},
		{"the final is not offered an older candidate of its own line", "desktop-v1.0.0",
			[]map[string]any{release("desktop-v1.0.0-rc.2")}, ""},
		{"but is offered the next line's candidate", "desktop-v1.0.0",
			[]map[string]any{release("desktop-v1.0.1-rc.1")}, "desktop-v1.0.1-rc.1"},
		{"a release older than the candidate is not offered", "desktop-v1.0.0-rc.1",
			[]map[string]any{release("desktop-v0.26.0")}, ""},
		{"nor an earlier candidate", "desktop-v1.0.0-rc.2",
			[]map[string]any{release("desktop-v1.0.0-rc.1")}, ""},
		{"a final still uploading leaves the complete candidate below it offered", "desktop-v1.0.0-rc.1",
			[]map[string]any{{"tag_name": "desktop-v1.0.0", "assets": assetsFor("SHA256SUMS")}, release("desktop-v1.0.0-rc.2")}, "desktop-v1.0.0-rc.2"},
		{"a plain tag flagged pre-release by hand is offered to nobody", "desktop-v1.0.0-rc.1",
			[]map[string]any{flagged("desktop-v1.0.0")}, ""},
		{"nor a flagged candidate to a launcher on a candidate", "desktop-v1.0.0-rc.1",
			[]map[string]any{flagged("desktop-v1.0.0-rc.2")}, ""},
		{"a draft is not offered", "desktop-v1.0.0-rc.1",
			[]map[string]any{{"tag_name": "desktop-v1.0.0-rc.2", "draft": true, "prerelease": false, "assets": complete}}, ""},
		{"a flagged newest is passed over for the newest unflagged one", "desktop-v0.25.0",
			[]map[string]any{flagged("desktop-v1.0.0-rc.2"), release("desktop-v1.0.0-rc.1")}, "desktop-v1.0.0-rc.1"},
	} {
		t.Run(c.name, func(t *testing.T) {
			releaseServer(t, c.releases)
			offer, _, err := FindUpgrade(context.Background(), c.running)
			if err != nil {
				t.Fatal(err)
			}
			got := ""
			if offer != nil {
				got = offer.To
			}
			if got != c.want {
				t.Fatalf("%s was offered %q, want %q", c.running, got, c.want)
			}
		})
	}
}

func TestOnlyHTTPSOrThisMachineIsRead(t *testing.T) {
	for raw, ok := range map[string]bool{
		"https://api.github.com/repos/a/b": true,
		"http://127.0.0.1:1234/x":          true,
		"http://localhost:1234/x":          true,
		"http://[::1]:1234/x":              true,
		"http://api.github.com/repos/a/b":  false,
		"ftp://example.com/x":              false,
		"file:///etc/passwd":               false,
	} {
		if got := allowedURL(raw) == nil; got != ok {
			t.Errorf("%s: allowed %v, want %v", raw, got, ok)
		}
	}
}

// releaseServer serves a GitHub-shaped release listing from this machine.
func releaseServer(t *testing.T, releases []map[string]any) *httptest.Server {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/releases" {
			http.NotFound(w, r)
			return
		}
		_ = json.NewEncoder(w).Encode(releases)
	}))
	t.Cleanup(server.Close)
	t.Setenv("DAEDALUS_RELEASES_API", server.URL)
	return server
}

func withVersion(t *testing.T, v string) {
	t.Helper()
	old := version
	version = v
	t.Cleanup(func() { version = old })
}

func assetsFor(names ...string) []map[string]any {
	var out []map[string]any
	for _, name := range names {
		out = append(out, map[string]any{"name": name, "browser_download_url": "http://127.0.0.1:1/" + name})
	}
	return out
}

func TestTheNewestCompleteReleaseIsOffered(t *testing.T) {
	asset, err := platformAsset(runtime.GOOS, runtime.GOARCH)
	if err != nil {
		t.Skip(err)
	}
	releaseServer(t, []map[string]any{
		// Newest by version but still uploading: no archive yet, so not offered.
		{"tag_name": "desktop-v0.15.0", "assets": assetsFor("SHA256SUMS")},
		// A candidate flagged pre-release, newer and complete: the flag withholds it.
		{"tag_name": "desktop-v0.16.0-rc1", "prerelease": true, "assets": assetsFor(asset, "SHA256SUMS", signatureAsset)},
		{"tag_name": "desktop-v0.17.0", "prerelease": true, "assets": assetsFor(asset, "SHA256SUMS", signatureAsset)},
		{"tag_name": "desktop-v0.18.0", "draft": true, "assets": assetsFor(asset, "SHA256SUMS", signatureAsset)},
		{"tag_name": "desktop-v0.13.0", "assets": assetsFor(asset, "SHA256SUMS", signatureAsset)},
		{"tag_name": "desktop-v0.14.0", "assets": assetsFor(asset, "SHA256SUMS", signatureAsset)},
		{"tag_name": "something-else-v9.0.0", "assets": assetsFor(asset, "SHA256SUMS", signatureAsset)},
	})
	offer, _, err := FindUpgrade(context.Background(), "desktop-v0.12.0")
	if err != nil {
		t.Fatal(err)
	}
	if offer == nil || offer.To != "desktop-v0.14.0" || offer.Asset != asset {
		t.Fatalf("offer = %+v, want desktop-v0.14.0", offer)
	}
	offer, _, err = FindUpgrade(context.Background(), "desktop-v0.14.0")
	if err != nil || offer != nil {
		t.Fatalf("the newest release was offered an upgrade: %+v %v", offer, err)
	}
}

func TestADevBuildIsNotOfferedAnything(t *testing.T) {
	if _, _, err := FindUpgrade(context.Background(), "dev"); err == nil {
		t.Fatal("a dev build was compared with releases")
	}
}

func TestAReleaseIsAnnouncedOnceItWasShown(t *testing.T) {
	p, _ := NewPaths(t.TempDir())
	if notified(p, "desktop-v0.13.0") {
		t.Fatal("announced before it was")
	}
	markNotified(p, "desktop-v0.13.0")
	if !notified(p, "desktop-v0.13.0") || notified(p, "desktop-v0.14.0") {
		t.Fatal("the record is wrong")
	}
}

func TestTheUpgradeCommandIsRunnableAsWritten(t *testing.T) {
	for _, c := range []struct{ goos, exe, data, want string }{
		{"linux", "/home/a b/Daedalus/daedalus-desktop", "/home/a b/Daedalus/data", `'/home/a b/Daedalus/daedalus-desktop' upgrade --data '/home/a b/Daedalus/data'`},
		{"darwin", "/Users/o'k/Daedalus.app/Contents/MacOS/daedalus-desktop", "/Users/o'k/data", `'/Users/o'\''k/Daedalus.app/Contents/MacOS/daedalus-desktop' upgrade --data '/Users/o'\''k/data'`},
		{"windows", `C:\Users\o'k\Daedalus\daedalus-desktop.exe`, `C:\Users\o'k\Daedalus\data`, `& 'C:\Users\o''k\Daedalus\daedalus-desktop.exe' upgrade --data 'C:\Users\o''k\Daedalus\data'`},
	} {
		if got := commandLineFor(c.goos, c.exe, c.data); got != c.want {
			t.Errorf("%s: %s", c.goos, got)
		}
	}
	if runtime.GOOS != "windows" {
		// And sh runs it: the quoting survives a real shell.
		line := commandLineFor("linux", "/bin/echo", "/tmp/x y")
		out, err := exec.Command("sh", "-c", line).Output()
		if err != nil || strings.TrimSpace(string(out)) != "upgrade --data /tmp/x y" {
			t.Fatalf("sh ran %q as %q, %v", line, out, err)
		}
	}
}

func TestTheNotificationAsksAndDoesNotInstall(t *testing.T) {
	n := UpgradeNotification(LangEN, Offer{From: "desktop-v0.12.0", To: "desktop-v0.13.0"})
	if n.Title != "Daedalus 0.13.0 is available" || n.Link != "" {
		t.Fatalf("notification = %+v", n)
	}
	ru := UpgradeNotification(LangRU, Offer{From: "desktop-v0.12.0", To: "desktop-v0.13.0"})
	if ru.Title == n.Title {
		t.Fatal("the Russian notification is the English one")
	}
}

func TestTheCheckCanBeTurnedOff(t *testing.T) {
	t.Setenv("DAEDALUS_UPDATE_CHECK", "off")
	if !updateCheckOff() {
		t.Fatal("DAEDALUS_UPDATE_CHECK=off did not turn it off")
	}
}

func TestChecksumLines(t *testing.T) {
	list := "aaaa  other.zip\n" +
		"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef  daedalus-desktop-linux-amd64.tar.gz\n"
	if got := checksumFor(list, "daedalus-desktop-linux-amd64.tar.gz"); got != "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef" {
		t.Fatalf("got %q", got)
	}
	if checksumFor(list, "other.zip") != "" || checksumFor(list, "missing") != "" {
		t.Fatal("a malformed or missing line was read as a checksum")
	}
}

func TestARunningLauncherAnnouncesANewReleaseOnce(t *testing.T) {
	asset, err := platformAsset(runtime.GOOS, runtime.GOARCH)
	if err != nil {
		t.Skip(err)
	}
	withVersion(t, "desktop-v0.12.0")
	releaseServer(t, []map[string]any{{"tag_name": "desktop-v0.13.0", "assets": assetsFor(asset, "SHA256SUMS", signatureAsset)}})
	delay, interval := releaseCheckDelay, releaseCheckInterval
	releaseCheckDelay, releaseCheckInterval = time.Millisecond, time.Millisecond
	t.Cleanup(func() { releaseCheckDelay, releaseCheckInterval = delay, interval })
	p, _ := NewPaths(t.TempDir())
	app := NewApp(p)
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	var shown []Notification
	done := make(chan struct{})
	go func() {
		app.CheckReleases(ctx, func(n Notification) error {
			// The first showing fails, as on a machine whose notifications are off for a moment; it is
			// tried again at the next check, and then recorded.
			shown = append(shown, n)
			if len(shown) == 1 {
				return errors.New("no notification daemon")
			}
			return nil
		})
		close(done)
	}()
	// Let it check several times, then stop it.
	for app.Status(ctx).Upgrade == nil && ctx.Err() == nil {
		time.Sleep(5 * time.Millisecond)
	}
	time.Sleep(50 * time.Millisecond)
	cancel()
	<-done
	if len(shown) != 2 || shown[1].Title != "Daedalus 0.13.0 is available" || !strings.Contains(shown[1].Body, "upgrade --data") {
		t.Fatalf("shown %+v", shown)
	}
	if offer := app.Status(context.Background()).Upgrade; offer == nil || offer.To != "desktop-v0.13.0" {
		t.Fatalf("the status does not carry the offer: %+v", offer)
	}
	if _, err := os.Stat(filepath.Join(p.Data, "state")); err == nil {
		t.Fatal("the check wrote more than its own note")
	}
}

// The app's "check for updates" button and the periodic check are one call, and the status the app
// reads afterwards says what it found, when, and this launcher's own version.
func TestACheckOnRequestIsWhatTheStatusSays(t *testing.T) {
	asset, err := platformAsset(runtime.GOOS, runtime.GOARCH)
	if err != nil {
		t.Skip(err)
	}
	t.Setenv("DAEDALUS_UPDATE_CHECK", "")
	saved := version
	version = "desktop-v0.12.0"
	t.Cleanup(func() { version = saved })
	releaseServer(t, []map[string]any{{"tag_name": "desktop-v0.14.0", "assets": assetsFor(asset, "SHA256SUMS", signatureAsset)}})
	p, _ := NewPaths(t.TempDir())
	app := NewApp(p)
	if got := app.Status(context.Background()); got.UpgradeChecked != "" || got.Upgrade != nil || got.Version != "desktop-v0.12.0" {
		t.Fatalf("before any check the status reads %+v", got)
	}
	offer, err := app.CheckUpgrade(context.Background())
	if err != nil || offer == nil || offer.To != "desktop-v0.14.0" {
		t.Fatalf("offer %+v, err %v", offer, err)
	}
	got := app.Status(context.Background())
	if got.Upgrade == nil || got.Upgrade.To != "desktop-v0.14.0" || got.UpgradeChecked == "" || got.UpgradeError != "" {
		t.Fatalf("after the check the status reads %+v", got)
	}

	version = "dev"
	if _, err := app.CheckUpgrade(context.Background()); err == nil {
		t.Fatal("a dev build checked releases")
	}
	if got := app.Status(context.Background()); got.UpgradeError == "" {
		t.Fatal("a check that could not run left no reason in the status")
	}
}
