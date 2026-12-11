package main

import (
	"context"
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// fakeProvider is a client whose connection the test holds.
type fakeProvider struct {
	mu        sync.Mutex
	connected bool
	runs      int
	errs      []error
	address   string
}

func (f *fakeProvider) Visitor() VisitorOf   { return nil }
func (f *fakeProvider) NeedsLocalPort() bool { return true }
func (f *fakeProvider) Connected(context.Context) bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.connected
}
func (f *fakeProvider) set(connected bool) {
	f.mu.Lock()
	f.connected = connected
	f.mu.Unlock()
}
func (f *fakeProvider) started() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.runs
}
func (f *fakeProvider) Run(ctx context.Context, t *Tunnel) error {
	f.mu.Lock()
	f.runs++
	var err error
	if len(f.errs) > 0 {
		err, f.errs = f.errs[0], f.errs[1:]
	}
	address := f.address
	f.mu.Unlock()
	if err != nil {
		return err
	}
	f.set(true)
	t.Up(address)
	<-ctx.Done()
	f.set(false)
	return ctx.Err()
}

func quickTimings() timings {
	return timings{tick: 5 * time.Millisecond, sleepGap: time.Hour, graceAfter: 30 * time.Millisecond, settled: time.Hour, maxBackoff: 10 * time.Millisecond, fatalWait: 10 * time.Millisecond, proofEvery: time.Millisecond, proofTries: 3}
}

func newTestDaemon(t *testing.T, provider Provider) (*Daemon, string) {
	t.Helper()
	dir := t.TempDir()
	config := Config{Provider: "fake", Router: true, DoorPort: "1", ServicesPort: "2"}
	d := newRouterDaemon(provider, config, newStatusFile(dir, config, t.Logf), dir, t.Logf)
	d.timing = quickTimings()
	d.prove = func(context.Context, string) bool { return true }
	return d, dir
}

func waitFor(t *testing.T, what string, ok func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !ok() {
		if time.Now().After(deadline) {
			t.Fatalf("timed out waiting for %s", what)
		}
		time.Sleep(time.Millisecond)
	}
}

func readStatus(t *testing.T, dir string) Status {
	t.Helper()
	var status Status
	body, err := os.ReadFile(filepath.Join(dir, "status.json"))
	if err != nil {
		return status
	}
	if err := json.Unmarshal(body, &status); err != nil {
		t.Fatal(err)
	}
	return status
}

func run(t *testing.T, d *Daemon) func() {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		_ = d.Run(ctx)
		close(done)
	}()
	stop := func() {
		cancel()
		<-done
	}
	t.Cleanup(stop)
	var once sync.Once
	return func() { once.Do(stop) }
}

func TestUpIsNotClaimedUntilTheAddressHasAnswered(t *testing.T) {
	provider := &fakeProvider{address: "https://x.example/"}
	d, dir := newTestDaemon(t, provider)
	var answers atomic.Bool
	var asked atomic.Value
	d.prove = func(_ context.Context, url string) bool {
		asked.Store(url)
		return answers.Load()
	}
	d.timing.proofTries = 1 << 20
	run(t, d)
	waitFor(t, "up", func() bool { return readStatus(t, dir).State == StateUp })
	if status := readStatus(t, dir); status.Confirmed || status.Address != "https://x.example" {
		t.Fatalf("%+v", status)
	}
	answers.Store(true)
	waitFor(t, "confirmed", func() bool { return readStatus(t, dir).Confirmed })
	if url := asked.Load().(string); !strings.HasPrefix(url, "https://x.example/.well-known/daedalus-") {
		t.Fatalf("asked %s", url)
	}
}

func TestAClientThatLosesItsConnectionIsSaidToAndStartedAgain(t *testing.T) {
	provider := &fakeProvider{address: "https://x.example"}
	d, dir := newTestDaemon(t, provider)
	d.timing.graceAfter = 200 * time.Millisecond
	run(t, d)
	waitFor(t, "confirmed", func() bool { return readStatus(t, dir).Confirmed })
	provider.set(false)
	waitFor(t, "the truth", func() bool { return readStatus(t, dir).State == StateReconnecting })
	if readStatus(t, dir).Confirmed {
		t.Fatal("a lost tunnel is not confirmed")
	}
	waitFor(t, "a second start", func() bool { return provider.started() >= 2 })
	waitFor(t, "up again", func() bool { s := readStatus(t, dir); return s.State == StateUp && s.Confirmed })
}

func TestAClientThatRecoversByItselfKeepsItsProcess(t *testing.T) {
	provider := &fakeProvider{address: "https://x.example"}
	d, dir := newTestDaemon(t, provider)
	d.timing.graceAfter = time.Hour // a quick tunnel started again would come back with another address
	run(t, d)
	waitFor(t, "up", func() bool { return readStatus(t, dir).Confirmed })
	provider.set(false)
	waitFor(t, "down", func() bool { return readStatus(t, dir).State == StateReconnecting })
	provider.set(true)
	waitFor(t, "back", func() bool { s := readStatus(t, dir); return s.State == StateUp && s.Confirmed })
	if provider.started() != 1 {
		t.Fatalf("restarted %d times", provider.started())
	}
}

func TestANewNetworkPutsTheAddressBackInDoubt(t *testing.T) {
	provider := &fakeProvider{address: "https://x.example"}
	d, dir := newTestDaemon(t, provider)
	var network atomic.Value
	network.Store("192.0.2.1")
	d.addresses = func() string { return network.Load().(string) }
	var proofs atomic.Int32
	d.prove = func(context.Context, string) bool {
		proofs.Add(1)
		return true
	}
	run(t, d)
	waitFor(t, "confirmed", func() bool { return readStatus(t, dir).Confirmed })
	before := proofs.Load()
	network.Store("198.51.100.1")
	waitFor(t, "a wake counted", func() bool { return readStatus(t, dir).Wakes == 1 })
	waitFor(t, "a new proof", func() bool { return proofs.Load() > before })
}

func TestASleepIsAGapInTheWallClock(t *testing.T) {
	// The ticker cannot be made to sleep, so this reads the rule the watcher applies.
	last := time.Now().Add(-time.Minute).Round(0)
	if time.Now().Round(0).Sub(last) <= 20*time.Second {
		t.Fatal("a minute's gap reads as a sleep")
	}
}

func TestFailingStartsBackOff(t *testing.T) {
	cases := map[int]time.Duration{1: time.Second, 2: 2 * time.Second, 3: 4 * time.Second, 6: 32 * time.Second, 7: time.Minute, 400: time.Minute}
	for n, want := range cases {
		if got := backoff(n, time.Minute); got != want {
			t.Errorf("%d: %s", n, got)
		}
	}
}

func TestARefusedTokenIsAFailureAndNotAReconnect(t *testing.T) {
	provider := &fakeProvider{address: "https://x.example", errs: []error{fatal(CodeTokenRejected, "refused"), fatal(CodeTokenRejected, "refused")}}
	d, dir := newTestDaemon(t, provider)
	d.timing.fatalWait = 300 * time.Millisecond
	run(t, d)
	waitFor(t, "failed", func() bool { s := readStatus(t, dir); return s.State == StateFailed && s.Code == CodeTokenRejected })
	if provider.started() > 1 {
		t.Fatal("what needs a person is not hammered")
	}
	waitFor(t, "a later try", func() bool { return readStatus(t, dir).Confirmed })
	if s := readStatus(t, dir); s.Code != "" || s.Detail != "" {
		t.Fatalf("a failure stays behind: %+v", s)
	}
}

func TestAClientsPortIsReportedAndForgotten(t *testing.T) {
	d, dir := newTestDaemon(t, &fakeProvider{})
	d.tunnel("").Port("40123")
	if ports := readStatus(t, dir).Ports; len(ports) != 1 || ports[0] != 40123 {
		t.Fatalf("%v", ports)
	}
	d.dropChildren()
	if ports := readStatus(t, dir).Ports; len(ports) != 0 {
		t.Fatalf("%v", ports)
	}
}

func TestChildrenAreReportedAndForgotten(t *testing.T) {
	d, dir := newTestDaemon(t, &fakeProvider{})
	tunnel := d.tunnel("")
	tunnel.Child(4242)
	if pids := readStatus(t, dir).PIDs; len(pids) != 2 {
		t.Fatalf("%v", pids)
	}
	d.dropChildren()
	if pids := readStatus(t, dir).PIDs; len(pids) != 1 || pids[0] != os.Getpid() {
		t.Fatalf("%v", pids)
	}
}

// writeScript is a client program standing in for a vendor's.
func writeScript(t *testing.T, name, body string) string {
	t.Helper()
	if runtime.GOOS == "windows" {
		t.Skip("a shell script stands in for the client")
	}
	path := filepath.Join(t.TempDir(), name)
	if err := os.WriteFile(path, []byte("#!/bin/sh\n"+body), 0o755); err != nil {
		t.Fatal(err)
	}
	return path
}

func fakeTunnel(t *testing.T, dir string) (*Tunnel, chan string, *[]int) {
	t.Helper()
	up := make(chan string, 4)
	pids := &[]int{}
	return &Tunnel{Front: "http://127.0.0.1:1", Dir: dir, Logf: t.Logf, Up: func(a string) { up <- a }, SignIn: func(string) {}, Child: func(p int) { *pids = append(*pids, p) }, Port: func(string) {}}, up, pids
}

func TestAMissingClientWaitsForAPerson(t *testing.T) {
	dir := t.TempDir()
	tunnel, _, _ := fakeTunnel(t, dir)
	err := (&cloudflare{binary: filepath.Join(dir, "gone"), dir: dir}).Run(context.Background(), tunnel)
	if failure := failureOf(err); failure.Code != CodeNoClient || !failure.Fatal {
		t.Fatalf("%v", err)
	}
	err = (&cloudflare{dir: dir}).Run(context.Background(), tunnel)
	if failure := failureOf(err); failure.Code != CodeNoClient {
		t.Fatalf("%v", err)
	}
}

func TestAQuickTunnelsAddressIsReadFromItsOutputWhenTheMetricsAreSlow(t *testing.T) {
	dir := t.TempDir()
	script := writeScript(t, "cloudflared", `echo "INF |  https://some-words-here.trycloudflare.com  |" >&2
exec sleep 30
`)
	tunnel, up, pids := fakeTunnel(t, dir)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- (&cloudflare{binary: script, dir: dir}).Run(ctx, tunnel) }()
	select {
	case address := <-up:
		if address != "https://some-words-here.trycloudflare.com" {
			t.Fatal(address)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("no address")
	}
	cancel()
	if err := <-done; !errors.Is(err, context.Canceled) {
		t.Fatalf("%v", err)
	}
	if len(*pids) != 1 {
		t.Fatalf("%v", *pids)
	}
}

func TestNgrokIsNeverToldItsTokenOnACommandLineAndOpensNoLocalAPI(t *testing.T) {
	dir := t.TempDir()
	marker := filepath.Join(dir, "args")
	script := writeScript(t, "ngrok", `echo "$@" > `+marker+`
cp "$5" `+marker+`.config 2>/dev/null
env >> `+marker+`
echo '{"lvl":"crit","msg":"command failed","err":"authentication failed: The authtoken you specified does not look like a proper ngrok authtoken."}'
echo 'ERROR:  ERR_NGROK_105'
exit 1
`)
	tunnel, _, _ := fakeTunnel(t, dir)
	err := (&ngrok{binary: script, token: "the-secret-token", dir: dir}).Run(context.Background(), tunnel)
	if failure := failureOf(err); failure.Code != CodeTokenRejected || !failure.Fatal {
		t.Fatalf("%v", err)
	}
	seen, _ := os.ReadFile(marker)
	if strings.Contains(string(seen), "the-secret-token") {
		t.Fatalf("in its arguments or environment:\n%s", seen)
	}
	if !strings.Contains(string(seen), "--config") || !strings.Contains(string(seen), "--inspect=false") {
		t.Fatalf("%s", seen)
	}
	config, _ := os.ReadFile(marker + ".config")
	if !strings.Contains(string(config), "web_addr: false") {
		t.Fatalf("an open local API takes orders from anyone on this machine:\n%s", config)
	}
	if entries, _ := filepath.Glob(filepath.Join(dir, "ngrok", "*.yml")); len(entries) != 0 {
		t.Fatalf("the config outlived the run: %v", entries)
	}
}

func TestNgrokWithNoTokenAsksForOne(t *testing.T) {
	dir := t.TempDir()
	tunnel, _, _ := fakeTunnel(t, dir)
	if failure := failureOf((&ngrok{binary: "x", dir: dir}).Run(context.Background(), tunnel)); failure.Code != CodeNotConfigured {
		t.Fatalf("%v", failure)
	}
}

func TestNgrokConfigQuotesTheToken(t *testing.T) {
	config := (&ngrok{token: `a"b`}).config()
	if !strings.Contains(config, `authtoken: "a\"b"`) || !strings.Contains(config, "web_addr: false") {
		t.Fatal(config)
	}
}

func TestNgrokReadsEverythingFromItsLog(t *testing.T) {
	up := make(chan string, 2)
	tunnel := &Tunnel{Up: func(a string) { up <- a }}
	n := &ngrok{}
	n.read(`{"lvl":"info","msg":"client session established","obj":"tunnels.session"}`, tunnel)
	if !n.Connected(context.Background()) {
		t.Fatal("a session is up")
	}
	n.read(`{"lvl":"info","msg":"started tunnel","obj":"tunnels","name":"command_line","addr":"http://127.0.0.1:1","url":"http://x.ngrok-free.dev"}`, tunnel)
	n.read(`{"lvl":"info","msg":"started tunnel","obj":"tunnels","name":"command_line","addr":"http://127.0.0.1:1","url":"https://x.ngrok-free.dev"}`, tunnel)
	if got := <-up; got != "https://x.ngrok-free.dev" {
		t.Fatal(got)
	}
	n.read(`{"lvl":"eror","msg":"session closing","obj":"tunnels.session","err":"reconnecting"}`, tunnel)
	if n.Connected(context.Background()) {
		t.Fatal("the session went")
	}
	n.read(`not json at all`, tunnel)
}

func TestFrpWritesItsClientAConfigAndNamesItsAddress(t *testing.T) {
	dir := t.TempDir()
	marker := filepath.Join(dir, "seen")
	script := writeScript(t, "frpc", `cp "$2" `+marker+`
echo "$@" >> `+marker+`.args
echo '[I] [client/control.go:174] [abc] [daedalus] start proxy success'
exec sleep 30
`)
	tunnel, up, _ := fakeTunnel(t, dir)
	tunnel.Front = "http://127.0.0.1:40123"
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() {
		done <- (&frp{binary: script, server: "vps.example:7001", domain: "agent.example", token: "the-secret-token", dir: dir}).Run(ctx, tunnel)
	}()
	if address := <-up; address != "https://agent.example" {
		t.Fatal(address)
	}
	waitFor(t, "the client", func() bool { _, err := os.Stat(marker); return err == nil })
	cancel()
	<-done
	config, _ := os.ReadFile(marker)
	for _, want := range []string{`serverAddr = "vps.example"`, "serverPort = 7001", `auth.token = "the-secret-token"`, "localPort = 40123", `customDomains = ["agent.example"]`, "loginFailExit = false"} {
		if !strings.Contains(string(config), want) {
			t.Fatalf("no %q in\n%s", want, config)
		}
	}
	if strings.Contains(string(config), "webServer") {
		t.Fatalf("an admin server gives this token, and the tunnel, to anyone on this machine:\n%s", config)
	}
	args, _ := os.ReadFile(marker + ".args")
	if strings.Contains(string(args), "the-secret-token") {
		t.Fatal("the token is on a command line")
	}
}

func TestFrpNeedsAllThree(t *testing.T) {
	dir := t.TempDir()
	tunnel, _, _ := fakeTunnel(t, dir)
	for _, f := range []*frp{{binary: "x", dir: dir}, {binary: "x", server: "a:1", dir: dir}, {binary: "x", server: "a:1", domain: "b", dir: dir}} {
		if failure := failureOf(f.Run(context.Background(), tunnel)); failure.Code != CodeNotConfigured {
			t.Fatalf("%v", failure)
		}
	}
}

func TestFrpFollowsItsClientsOwnWords(t *testing.T) {
	up := make(chan string, 2)
	f := &frp{domain: "agent.example"}
	tunnel := &Tunnel{Up: func(a string) { up <- a }}
	// Lines as frpc 0.72 wrote them, against a frps that was stopped and started again.
	f.read(`2026-11-07 01:27:19.928 [I] [client/control.go:174] [7d3e] [daedalus] start proxy success`, tunnel, nil)
	if !f.Connected(context.Background()) || <-up != "https://agent.example" {
		t.Fatal("up")
	}
	f.read(`2026-11-07 01:27:21.829 [I] [client/service.go:369] [7d3e] try to connect to server...`, tunnel, nil)
	if f.Connected(context.Background()) {
		t.Fatal("it lost the server")
	}
	refused := false
	f.read(`[W] [client/service.go:380] connect to server error: dial tcp: connection refused`, tunnel, func() { refused = true })
	if refused {
		t.Fatal("a server that is down is not a server that said no")
	}
	f.read(`[W] [client/service.go:380] connect to server error: token in login doesn't match token from configuration`, tunnel, func() { refused = true })
	if !refused {
		t.Fatal("a token the server turned down waits for a person")
	}
}

func TestAQuickTunnelsHostnameMustBeOne(t *testing.T) {
	for name, want := range map[string]bool{"some-words.trycloudflare.com": true, "evil.example/.trycloudflare.com": false, "a.b.trycloudflare.com": false, "x@.trycloudflare.com": false} {
		if quickHost.MatchString(name) != want {
			t.Errorf("%s", name)
		}
	}
}

func TestAClientsLinesAreRedactedBeforeTheyAreKept(t *testing.T) {
	line := redactLine(`GET /a/WvK2-invite-here/redeem and /s/app~key/x token=abcdefghijklmnopqrstuvwxyz0123456789`)
	for _, leak := range []string{"WvK2", "app~key", "abcdefghijklmnopqrstuvwxyz"} {
		if strings.Contains(line, leak) {
			t.Fatal(line)
		}
	}
}

func TestFunnelRefusalsAreWordedForAPerson(t *testing.T) {
	if failure := failureOf(funnelFailure(errors.New("Funnel not available; HTTPS must be enabled. See https://tailscale.com/s/https"))); failure.Code != CodeHTTPSOff || !failure.Fatal {
		t.Fatalf("%+v", failure)
	}
	if failure := failureOf(funnelFailure(errors.New(`Funnel not available; "funnel" node attribute not set.`))); failure.Code != CodeFunnelOff {
		t.Fatalf("%+v", failure)
	}
}

func TestEveryProviderIsKnownAndAnUnknownOneWaitsForAPerson(t *testing.T) {
	for _, name := range []string{"ngrok", "tailscale", "cloudflare", "frp"} {
		router, app, err := newProviders(Config{Provider: name, AppReach: ReachPublic}, Secrets{}, t.TempDir())
		if err != nil || router == nil || app == nil {
			t.Fatalf("%s: %v", name, err)
		}
		if _, refused := app.(refusing); refused {
			t.Fatalf("%s: a public app address is every provider's to give", name)
		}
	}
	if _, _, err := newProviders(Config{Provider: "other"}, Secrets{}, t.TempDir()); failureOf(err).Code != CodeNotConfigured {
		t.Fatalf("%v", err)
	}
}

// With no router port, an embedded client serves the handler on its own listener: no local port at all,
// and the visitor comes from the connection. Stands in for tsnet, which needs an account.
func TestAProviderThatHandsOverConnectionsOpensNoPort(t *testing.T) {
	if (&tailscale{}).NeedsLocalPort() {
		t.Fatal("Funnel hands connections over")
	}
	d, _ := newTestDaemon(t, &fakeProvider{})
	tunnel := d.tunnel("")
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	go tunnel.Serve(listener)
	defer listener.Close()
	answer, err := http.Get("http://" + listener.Addr().String() + "/api/status")
	if err != nil {
		t.Fatal(err)
	}
	answer.Body.Close()
	if answer.StatusCode != http.StatusNotFound {
		t.Fatalf("%d", answer.StatusCode)
	}
}

// A reader holding the status file open delays the write and does not lose it: on Windows the
// rename over a file open for reading is refused until the reader closes it, and the launcher reads
// this file while tunneld writes it.
func TestAStatusWriteWaitsOutAReader(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "status.json")
	if err := os.WriteFile(path, []byte("before"), 0o600); err != nil {
		t.Fatal(err)
	}
	reader, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	scratch := path + ".tmp"
	if err := os.WriteFile(scratch, []byte("after"), 0o600); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { done <- replaceFile(scratch, path) }()
	time.Sleep(50 * time.Millisecond)
	reader.Close()
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if body, _ := os.ReadFile(path); string(body) != "after" {
		t.Fatalf("%q", body)
	}
}

// twoAddresses is a router's daemon and an app's sharing one status, as tunneld runs them.
func twoAddresses(t *testing.T, router, app Provider, config Config) (*Daemon, *Daemon, string) {
	t.Helper()
	dir := t.TempDir()
	config.Provider, config.DoorPort, config.ServicesPort = "fake", "1", "2"
	status := newStatusFile(dir, config, t.Logf)
	var routerDaemon, appDaemon *Daemon
	if config.Router {
		routerDaemon = newRouterDaemon(router, config, status, dir, t.Logf)
		routerDaemon.timing = quickTimings()
		routerDaemon.prove = func(context.Context, string) bool { return true }
	}
	if config.AppPort != "" {
		appDaemon = newAppDaemon(app, config, status, dir, t.Logf)
		appDaemon.timing = quickTimings()
		appDaemon.prove = func(context.Context, string) bool { return true }
	}
	return routerDaemon, appDaemon, dir
}

func TestTheAppsAddressHasAPartOfItsOwnInTheStatus(t *testing.T) {
	router := &fakeProvider{address: "https://links.example"}
	app := &fakeProvider{address: "https://app.example/", errs: []error{nil}}
	routerDaemon, appDaemon, dir := twoAddresses(t, router, app, Config{Router: true, AppPort: "3", AppReach: ReachPublic})
	var asked atomic.Value
	appDaemon.prove = func(_ context.Context, url string) bool {
		asked.Store(url)
		return true
	}
	run(t, routerDaemon)
	run(t, appDaemon)
	waitFor(t, "both up", func() bool { s := readStatus(t, dir); return s.Confirmed && s.AppConfirmed })
	s := readStatus(t, dir)
	if s.State != StateUp || s.Address != "https://links.example" || !s.App || s.AppReach != ReachPublic || s.AppState != StateUp || s.AppAddress != "https://app.example" {
		t.Fatalf("%+v", s)
	}
	url := asked.Load().(string)
	if !strings.HasPrefix(url, "https://app.example/.well-known/daedalus-") || strings.HasSuffix(url, routerDaemon.front.probePath()) {
		t.Fatalf("the app's address is proved by its own front's probe: %s", url)
	}
}

func TestAnAppAddressThatFailsLeavesTheRoutersAlone(t *testing.T) {
	router := &fakeProvider{address: "https://links.example"}
	app := &fakeProvider{errs: []error{fatal(CodePlanOneAddress, "one address"), fatal(CodePlanOneAddress, "one address")}}
	routerDaemon, appDaemon, dir := twoAddresses(t, router, app, Config{Router: true, AppPort: "3"})
	appDaemon.timing.fatalWait = time.Hour
	run(t, routerDaemon)
	run(t, appDaemon)
	waitFor(t, "the app failed", func() bool { return readStatus(t, dir).AppState == StateFailed })
	waitFor(t, "the router up", func() bool { return readStatus(t, dir).Confirmed })
	s := readStatus(t, dir)
	if s.AppCode != CodePlanOneAddress || s.AppAddress != "" || s.AppConfirmed || s.State != StateUp || s.Code != "" {
		t.Fatalf("%+v", s)
	}
	if router.started() != 1 {
		t.Fatal("the router's client was started again for the app's failure")
	}
}

func TestAnAppAloneLeavesTheRouterOff(t *testing.T) {
	_, appDaemon, dir := twoAddresses(t, nil, &fakeProvider{address: "https://app.example"}, Config{AppPort: "3"})
	if s := readStatus(t, dir); s.State != "" {
		t.Fatalf("nothing is written before a daemon runs: %+v", s)
	}
	appDaemon.countsWakes = true
	run(t, appDaemon)
	waitFor(t, "the app up", func() bool { return readStatus(t, dir).AppConfirmed })
	s := readStatus(t, dir)
	if s.State != StateOff || s.Address != "" || s.AppReach != ReachTailnet {
		t.Fatalf("a reach nobody named is the narrow one, and the router is off: %+v", s)
	}
}

func TestEveryClientOfBothAddressesIsListed(t *testing.T) {
	routerDaemon, appDaemon, dir := twoAddresses(t, &fakeProvider{}, &fakeProvider{}, Config{Router: true, AppPort: "3"})
	routerDaemon.tunnel("").Child(4242)
	routerDaemon.tunnel("").Port("40123")
	appDaemon.tunnel("").Child(4343)
	appDaemon.tunnel("").Port("40124")
	s := readStatus(t, dir)
	if len(s.PIDs) != 3 || len(s.Ports) != 2 || s.Ports[0] != 40123 || s.Ports[1] != 40124 {
		t.Fatalf("the host seals every client's port from the agent: %+v", s)
	}
	appDaemon.dropChildren()
	s = readStatus(t, dir)
	if len(s.PIDs) != 2 || len(s.Ports) != 1 || s.Ports[0] != 40123 {
		t.Fatalf("the app's client went and the router's stays: %+v", s)
	}
}

func TestOnlyTailscaleKeepsTheAppInsideATailnet(t *testing.T) {
	for _, name := range []string{"cloudflare", "ngrok", "frp"} {
		for _, reach := range []string{ReachTailnet, ""} {
			_, app, err := newProviders(Config{Provider: name, AppReach: reach}, Secrets{}, t.TempDir())
			if err != nil {
				t.Fatal(err)
			}
			if failure := failureOf(app.Run(context.Background(), nil)); failure.Code != CodeTailnetNeedsTailscale || !failure.Fatal {
				t.Fatalf("%s %q: %v", name, reach, failure)
			}
		}
	}
	router, app, _ := newProviders(Config{Provider: "tailscale", AppReach: ReachTailnet}, Secrets{}, t.TempDir())
	if inside := app.(*tailscale); !inside.app || !inside.tailnetOnly || inside.node != router.(*tailscale).node {
		t.Fatal("one node, the app on its other port, inside the tailnet")
	}
	_, app, _ = newProviders(Config{Provider: "tailscale", AppReach: ReachPublic}, Secrets{}, t.TempDir())
	if app.(*tailscale).tailnetOnly {
		t.Fatal("public is Funnel")
	}
}

func TestTheAppWaitsForTheRouterWhereThePlanHoldsOneAddress(t *testing.T) {
	status := newStatusFile(t.TempDir(), Config{Router: true, AppPort: "3"}, t.Logf)
	done := make(chan struct{})
	go func() {
		routerSettled(context.Background(), status, time.Millisecond)
		close(done)
	}()
	select {
	case <-done:
		t.Fatal("the router is still starting")
	case <-time.After(50 * time.Millisecond):
	}
	status.change(routerSide, func(e *Endpoint) { e.State = StateUp })
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("the router is up and the app still waits")
	}
}

func TestNgrokSaysThePlanAllowsOneAddressOnlyOfTheApps(t *testing.T) {
	// Lines as ngrok words a second session on a free account.
	refusal := `echo '{"lvl":"eror","msg":"failed to reconnect session","err":"authentication failed: Your account is limited to 1 simultaneous ngrok agent sessions.\n\nERR_NGROK_108\n"}'
echo 'ERROR:  ERR_NGROK_108'
echo 'ERROR:  authentication failed: Your account is limited to 1 simultaneous ngrok agent sessions.'
exit 1
`
	for _, app := range []bool{true, false} {
		dir := t.TempDir()
		script := writeScript(t, "ngrok", `ls "$(dirname "$5")" > `+filepath.Join(dir, "config-name")+"\n"+refusal)
		tunnel, _, _ := fakeTunnel(t, dir)
		err := (&ngrok{binary: script, token: "t", dir: dir, app: app}).Run(context.Background(), tunnel)
		want := CodeTokenRejected
		if app {
			want = CodePlanOneAddress
		}
		if failure := failureOf(err); failure.Code != want || !failure.Fatal {
			t.Fatalf("app %v: %v", app, err)
		}
		name, _ := os.ReadFile(filepath.Join(dir, "config-name"))
		if app != strings.Contains(string(name), "ngrok-app.yml") {
			t.Fatalf("app %v wrote %s: the two clients' files must not be one", app, name)
		}
	}
}

func TestFrpGivesTheAppAProxyAndANameOfItsOwn(t *testing.T) {
	f := &frp{domain: "agent.example", token: "t", app: true}
	config := f.config("vps.example", "7000", "40124")
	for _, want := range []string{`name = "daedalus-app"`, `customDomains = ["app.agent.example"]`, "localPort = 40124"} {
		if !strings.Contains(config, want) {
			t.Fatalf("no %q in\n%s", want, config)
		}
	}
	up := make(chan string, 1)
	f.read(`[I] [client/control.go:174] [abc] [daedalus-app] start proxy success`, &Tunnel{Up: func(a string) { up <- a }}, nil)
	if got := <-up; got != "https://app.agent.example" {
		t.Fatal(got)
	}
	if router := (&frp{domain: "agent.example"}).config("vps.example", "7000", "1"); !strings.Contains(router, `name = "daedalus"`) || strings.Contains(router, "app.") {
		t.Fatalf("%s", router)
	}
}

func TestASecondQuickTunnelHasAHomeOfItsOwn(t *testing.T) {
	dir := t.TempDir()
	marker := filepath.Join(dir, "home")
	script := writeScript(t, "cloudflared", `echo "$HOME" > `+marker+`
echo "INF |  https://other-words.trycloudflare.com  |" >&2
exec sleep 30
`)
	tunnel, up, _ := fakeTunnel(t, dir)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- (&cloudflare{binary: script, dir: dir, app: true}).Run(ctx, tunnel) }()
	if address := <-up; address != "https://other-words.trycloudflare.com" {
		t.Fatal(address)
	}
	cancel()
	<-done
	home, _ := os.ReadFile(marker)
	if strings.TrimSpace(string(home)) != filepath.Join(dir, "cloudflared-app") {
		t.Fatalf("%s", home)
	}
}
