package main

// The daemon: one address through one provider's client, kept alive, and an honest status. A tunneld
// holding both the router's address and the app's runs two, which share the status file and, with
// Tailscale, the one node.
//
// Nothing is documented about how these clients behave after a laptop sleeps, and a process that is still
// running says nothing about whether it holds a connection. So the state comes from asking the client,
// every few seconds, and the address is proved by a request that goes out through it and comes back.
//
// A sleep shows up as a gap in the wall clock, a change of network as a change in this machine's
// addresses. Either marks the moment to look harder, and a client that has not recovered by itself soon
// after is started again. Not at once: a quick tunnel that is restarted comes back with a new address,
// and links already handed out die with the old one, so it gets its chance to reconnect first (cloudflared
// took it after minutes and not after half an hour, in what was measured: see desktop/README.md).

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Timings, which the tests shorten.
type timings struct {
	tick       time.Duration // how often the client is asked
	sleepGap   time.Duration // a tick this late means the machine slept
	graceAfter time.Duration // how long a client may be down before it is started again
	settled    time.Duration // how long a start must last to reset the backoff
	maxBackoff time.Duration
	fatalWait  time.Duration // how long to wait before trying again what needs a person
	proofEvery time.Duration // first wait between proofs of the address, doubling
	proofTries int
}

func defaultTimings() timings {
	return timings{tick: 5 * time.Second, sleepGap: 20 * time.Second, graceAfter: 45 * time.Second, settled: time.Minute, maxBackoff: time.Minute, fatalWait: time.Minute, proofEvery: 2 * time.Second, proofTries: 8}
}

// backoff is the delay before the n-th start in a row that did not last.
func backoff(n int, most time.Duration) time.Duration {
	if n <= 1 {
		return time.Second
	}
	if n > 16 {
		return most
	}
	delay := time.Second << (n - 1)
	if delay > most {
		return most
	}
	return delay
}

// front is what an address shows: the router, or the app's front.
type front interface {
	http.Handler
	Server(connContext func(context.Context, net.Conn) context.Context) *http.Server
	probePath() string
	namesNobody() bool
}

// Daemon holds one address: one provider's client, kept alive, and that address's part of the status.
type Daemon struct {
	provider Provider
	status   *statusFile
	side     endpointSide
	front    front
	dir      string
	timing   timings
	logf     func(string, ...any)
	// countsWakes is set on one daemon of the two, so that one sleep is counted once.
	countsWakes bool
	// saysSignIn puts this address in the sign_in state while a person is needed. The router's does;
	// the app's stays starting, and the page is in the one sign_in field the two share, because it is
	// the one node's sign-in either way.
	saysSignIn bool
	// before, when set, is waited on before the first start.
	before func(ctx context.Context)
	// addresses names this machine's network, and is a variable for the tests.
	addresses func() string
	// prove fetches a URL through the public address, and is a variable for the tests.
	prove func(ctx context.Context, url string) bool

	mu        sync.Mutex
	stopRun   context.CancelFunc
	children  map[int]bool
	ports     []int
	listener  net.Listener
	downSince time.Time
	proving   context.CancelFunc
}

func randomPath() string {
	b := make([]byte, 16)
	if _, err := rand.Read(b); err != nil {
		return "/.well-known/daedalus-" + fmt.Sprint(time.Now().UnixNano())
	}
	return "/.well-known/daedalus-" + hex.EncodeToString(b)
}

func newDaemon(provider Provider, side endpointSide, shown front, status *statusFile, dir string, logf func(string, ...any)) *Daemon {
	d := &Daemon{
		provider:  provider,
		status:    status,
		side:      side,
		front:     shown,
		dir:       dir,
		timing:    defaultTimings(),
		logf:      logf,
		addresses: machineAddresses,
		prove:     proveAddress,
		children:  map[int]bool{},
	}
	if p, ok := provider.(prover); ok {
		d.prove = p.Prove
	}
	return d
}

// newRouterDaemon holds the router's address: agent links and shared services.
func newRouterDaemon(provider Provider, config Config, status *statusFile, dir string, logf func(string, ...any)) *Daemon {
	d := newDaemon(provider, routerSide, NewRouter(config.DoorPort, config.ServicesPort, randomPath(), provider.Visitor()), status, dir, logf)
	d.countsWakes, d.saysSignIn = true, true
	return d
}

// newAppDaemon holds the app's address, in front of the host's remote door.
func newAppDaemon(provider Provider, config Config, status *statusFile, dir string, logf func(string, ...any)) *Daemon {
	return newDaemon(provider, appSide, NewAppFront(config.AppPort, randomPath(), provider.Visitor()), status, dir, logf)
}

var proofClient = &http.Client{
	Timeout: 10 * time.Second,
	// Refuse to follow: an address that redirects is not answering as this router would.
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	Transport:     &http.Transport{Proxy: http.ProxyFromEnvironment, DisableKeepAlives: true},
}

func proveAddress(ctx context.Context, url string) bool {
	return proveThrough(ctx, proofClient, url)
}

// proveThrough is a proof by one client: a request to the probe's path that comes back with the 204
// only this process gives.
func proveThrough(ctx context.Context, client *http.Client, url string) bool {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return false
	}
	// A vendor's page for browsers must not stand between this and the router.
	request.Header.Set("User-Agent", "daedalus-tunneld")
	request.Header.Set("ngrok-skip-browser-warning", "1")
	answer, err := client.Do(request)
	if err != nil {
		return false
	}
	defer answer.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(answer.Body, 4096))
	return answer.StatusCode == http.StatusNoContent
}

// machineAddresses is every address of every interface that is up, sorted. Loopback is left out, and so
// are the link-local addresses that come and go by themselves.
func machineAddresses() string {
	interfaces, err := net.Interfaces()
	if err != nil {
		return ""
	}
	var found []string
	for _, item := range interfaces {
		if item.Flags&net.FlagUp == 0 || item.Flags&net.FlagLoopback != 0 {
			continue
		}
		addresses, err := item.Addrs()
		if err != nil {
			continue
		}
		for _, address := range addresses {
			prefix, ok := address.(*net.IPNet)
			if ok && !prefix.IP.IsLinkLocalUnicast() {
				found = append(found, prefix.IP.String())
			}
		}
	}
	sort.Strings(found)
	return strings.Join(found, ",")
}

// Run holds the address until ctx ends, and leaves the status saying so.
func (d *Daemon) Run(ctx context.Context) error {
	local := ""
	if d.provider.NeedsLocalPort() {
		listener, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			return err
		}
		d.listener = listener
		server := d.front.Server(nil)
		go func() { _ = server.Serve(listener) }()
		defer server.Close()
		local = "http://" + listener.Addr().String()
	}
	if d.before != nil {
		d.before(ctx)
	}
	go d.watch(ctx)
	starts := 0
	for ctx.Err() == nil {
		runContext, stop := context.WithCancel(ctx)
		d.mu.Lock()
		d.stopRun = stop
		d.mu.Unlock()
		started := time.Now()
		err := d.provider.Run(runContext, d.tunnel(local))
		stop()
		d.endProof()
		d.dropChildren()
		if ctx.Err() != nil {
			break
		}
		if time.Since(started) > d.timing.settled {
			starts = 0
		}
		starts++
		failure := failureOf(orLost(err))
		wait := backoff(starts, d.timing.maxBackoff)
		if failure.Fatal {
			wait = d.timing.fatalWait
			d.status.change(d.side, func(e *Endpoint) {
				e.State, e.Code, e.Detail, e.Confirmed = StateFailed, failure.Code, failure.Detail, false
			})
			d.status.update(func(s *Status) { s.SignIn = "" })
		} else {
			d.status.change(d.side, func(e *Endpoint) { e.State, e.Detail, e.Confirmed = StateReconnecting, failure.Detail, false })
		}
		d.logf("%s stopped (%s); trying again in %s", d.side.name, redactLine(failure.Detail), wait)
		select {
		case <-ctx.Done():
		case <-time.After(wait):
		}
	}
	return nil
}

func orLost(err error) error {
	if err == nil || errors.Is(err, context.Canceled) {
		return errors.New("the connection was lost")
	}
	return err
}

func (d *Daemon) tunnel(local string) *Tunnel {
	return &Tunnel{
		Front: local,
		Dir:   d.dir,
		Logf:  d.logf,
		Serve: func(listener net.Listener) error {
			return d.front.Server(d.connContext()).Serve(listener)
		},
		Up: func(address string) {
			d.status.change(d.side, func(e *Endpoint) {
				e.State, e.Address, e.Code, e.Detail, e.Confirmed = StateUp, strings.TrimRight(address, "/"), "", "", false
			})
			d.status.update(func(s *Status) { s.SignIn = "" })
			d.startProof()
		},
		SignIn: func(url string) {
			d.status.update(func(s *Status) { s.SignIn = url })
			if d.saysSignIn {
				d.status.change(d.side, func(e *Endpoint) { e.State = StateSignIn })
			}
		},
		Child: func(pid int) {
			d.mu.Lock()
			d.children[pid] = true
			pids, ports := d.pids(), d.ports
			d.mu.Unlock()
			d.status.clients(d.side, pids, ports)
		},
		Port: func(port string) {
			if number, err := strconv.Atoi(port); err == nil {
				d.mu.Lock()
				d.ports = []int{number}
				pids := d.pids()
				d.mu.Unlock()
				d.status.clients(d.side, pids, []int{number})
			}
		},
	}
}

func (d *Daemon) connContext() func(context.Context, net.Conn) context.Context {
	if _, ok := d.provider.(*tailscale); ok {
		return nodeContext
	}
	return nil
}

// pids are this address's client processes. Called with the lock held.
func (d *Daemon) pids() []int {
	var pids []int
	for pid := range d.children {
		pids = append(pids, pid)
	}
	sort.Ints(pids)
	return pids
}

func (d *Daemon) dropChildren() {
	d.mu.Lock()
	d.children, d.ports = map[int]bool{}, nil
	d.mu.Unlock()
	d.status.clients(d.side, nil, nil)
}

// startProof sends a request out through the public address and waits for it to come back to the router,
// with a few tries because a new name takes a moment to spread.
func (d *Daemon) startProof() {
	d.endProof()
	ctx, stop := context.WithCancel(context.Background())
	d.mu.Lock()
	d.proving = stop
	d.mu.Unlock()
	address := d.status.endpoint(d.side).Address
	go func() {
		wait := d.timing.proofEvery
		for try := 0; try < d.timing.proofTries; try++ {
			if d.prove(ctx, address+d.front.probePath()) {
				d.status.change(d.side, func(e *Endpoint) {
					if e.State == StateUp && e.Address == address {
						e.Confirmed = true
					}
				})
				return
			}
			select {
			case <-ctx.Done():
				return
			case <-time.After(wait):
			}
			wait *= 2
		}
		d.logf("%s did not answer through the tunnel yet", d.side.name)
	}()
}

func (d *Daemon) endProof() {
	d.mu.Lock()
	stop := d.proving
	d.proving = nil
	d.mu.Unlock()
	if stop != nil {
		stop()
	}
}

// watch asks the client how it is, notices a sleep or a new network, and restarts what did not recover.
func (d *Daemon) watch(ctx context.Context) {
	ticker := time.NewTicker(d.timing.tick)
	defer ticker.Stop()
	last := time.Now()
	network := d.addresses()
	for {
		select {
		case <-ctx.Done():
			return
		case now := <-ticker.C:
			// Round(0) drops the monotonic reading, which stands still while a machine sleeps.
			slept := now.Round(0).Sub(last.Round(0)) > d.timing.sleepGap
			last = now
			moved := false
			if current := d.addresses(); current != network {
				network, moved = current, true
			}
			if slept || moved {
				d.logf("the machine slept or changed network; looking at the tunnel again")
				// Measured: for some seconds after a thaw the address is dead and the last proof still
				// says otherwise, so what was proved before is not carried across.
				d.status.change(d.side, func(e *Endpoint) { e.Confirmed = false })
				if d.countsWakes {
					d.status.update(func(s *Status) { s.Wakes++ })
				}
			}
			d.look(ctx, slept || moved)
			if d.front.namesNobody() && !d.status.read().VisitorUnknown {
				d.logf("the provider names no visitor: everyone through it counts as one address")
				d.status.update(func(s *Status) { s.VisitorUnknown = true })
			}
		}
	}
}

// look reads the client's own state into the status. Only a tunnel that has been up is judged: one that
// is starting, waiting for a sign-in or failed has its own state.
func (d *Daemon) look(ctx context.Context, jolted bool) {
	state := d.status.endpoint(d.side).State
	if state != StateUp && state != StateReconnecting {
		return
	}
	asked, cancel := context.WithTimeout(ctx, d.timing.tick)
	defer cancel()
	connected := d.provider.Connected(asked)
	switch {
	case connected:
		d.mu.Lock()
		d.downSince = time.Time{}
		d.mu.Unlock()
		if state != StateUp || jolted {
			d.status.change(d.side, func(e *Endpoint) { e.State, e.Detail = StateUp, "" })
			// Whether the address still answers is exactly what a sleep puts in doubt.
			d.startProof()
		}
	case ctx.Err() == nil:
		d.mu.Lock()
		if d.downSince.IsZero() {
			d.downSince = time.Now()
		}
		since, stop := d.downSince, d.stopRun
		d.mu.Unlock()
		d.status.change(d.side, func(e *Endpoint) { e.State, e.Confirmed = StateReconnecting, false })
		if time.Since(since) > d.timing.graceAfter && stop != nil {
			d.logf("the client did not recover by itself; starting it again")
			d.mu.Lock()
			d.downSince = time.Time{}
			d.mu.Unlock()
			stop()
		}
	}
}
