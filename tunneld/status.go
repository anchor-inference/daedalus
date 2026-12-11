package main

// What the launcher reads. A file and not a socket: the launcher may read it from a request handler,
// from a start that has not reached the daemon yet, and after the daemon has died, and each of those
// has a true answer in the last thing written. Renamed into place, so a reader never sees half of it.
//
// One file for both addresses a daemon may hold, the router's and the app's: the launcher passes the
// whole of it to the host, and the host seals every client's port from the agent, whichever address
// that client serves, so the processes and ports are one list.

import (
	"encoding/json"
	"os"
	"path/filepath"
	"sort"
	"sync"
	"time"
)

// The states a tunnel reports. "up" means its client holds a connection; Confirmed says that a request
// to the public address has also come back through it, which is the only proof the address answers.
const (
	StateOff          = "off"
	StateStarting     = "starting"
	StateSignIn       = "sign_in"
	StateUp           = "up"
	StateReconnecting = "reconnecting"
	StateFailed       = "failed"
)

// Failure codes, which the app words in the operator's language. Detail stays in English for the log.
const (
	CodeNoClient      = "no_client"
	CodeTokenRejected = "token_rejected"
	CodeBlocked       = "blocked"
	CodeHTTPSOff      = "https_off"
	CodeFunnelOff     = "funnel_off"
	CodeServerRefused = "server_refused"
	CodeNotConfigured = "not_configured"
	CodeOther         = "other"
	// CodePlanOneAddress is a provider turning down a second address beside the first, which is what
	// ngrok's free plan does to the app's endpoint while the router's holds the one it allows.
	CodePlanOneAddress = "plan_one_address"
	// CodeTailnetNeedsTailscale is an app asked to answer only inside a tailnet through another provider.
	CodeTailnetNeedsTailscale = "tailnet_needs_tailscale"
)

// The reaches of the app's address: only the operator's own tailnet, or anyone on the internet.
const (
	ReachTailnet = "tailnet"
	ReachPublic  = "public"
)

// Endpoint is how one address stands: the router's or the app's.
type Endpoint struct {
	State     string
	Address   string
	Code      string
	Detail    string
	Confirmed bool
	Since     time.Time
}

// Status is the whole of status.json. The unprefixed fields are the router's address, "off" when the
// router is not wanted, and the app_ ones the app's.
type Status struct {
	Provider  string    `json:"provider"`
	State     string    `json:"state"`
	Address   string    `json:"address,omitempty"`
	SignIn    string    `json:"sign_in,omitempty"`
	Code      string    `json:"code,omitempty"`
	Detail    string    `json:"detail,omitempty"`
	Confirmed bool      `json:"confirmed"`
	Since     time.Time `json:"since"`
	Updated   time.Time `json:"updated"`
	// PIDs are this process and any client it runs. The host keeps them out of its tunnel watch: they
	// come by way of the launcher, so nothing the agent raises can name itself the app's own.
	PIDs []int `json:"pids"`
	// Ports are the loopback ports a client opened for itself, which the host seals from the agent.
	Ports []int `json:"ports,omitempty"`
	Wakes int   `json:"wakes"`
	// VisitorUnknown says the provider did not name a visitor: everyone through it then counts as one
	// address to every limit.
	VisitorUnknown bool `json:"visitor_unknown,omitempty"`

	App          bool      `json:"app"`
	AppReach     string    `json:"app_reach"`
	AppState     string    `json:"app_state"`
	AppAddress   string    `json:"app_address"`
	AppCode      string    `json:"app_code"`
	AppDetail    string    `json:"app_detail"`
	AppConfirmed bool      `json:"app_confirmed"`
	AppSince     time.Time `json:"app_since"`
}

// endpointSide reads and writes one address's fields of the status.
type endpointSide struct {
	// name is how the log speaks of this address.
	name string
	get  func(*Status) Endpoint
	set  func(*Status, Endpoint)
}

var routerSide = endpointSide{
	name: "the address",
	get: func(s *Status) Endpoint {
		return Endpoint{State: s.State, Address: s.Address, Code: s.Code, Detail: s.Detail, Confirmed: s.Confirmed, Since: s.Since}
	},
	set: func(s *Status, e Endpoint) {
		s.State, s.Address, s.Code, s.Detail, s.Confirmed, s.Since = e.State, e.Address, e.Code, e.Detail, e.Confirmed, e.Since
	},
}

var appSide = endpointSide{
	name: "the app's address",
	get: func(s *Status) Endpoint {
		return Endpoint{State: s.AppState, Address: s.AppAddress, Code: s.AppCode, Detail: s.AppDetail, Confirmed: s.AppConfirmed, Since: s.AppSince}
	},
	set: func(s *Status, e Endpoint) {
		s.AppState, s.AppAddress, s.AppCode, s.AppDetail, s.AppConfirmed, s.AppSince = e.State, e.Address, e.Code, e.Detail, e.Confirmed, e.Since
	},
}

type statusFile struct {
	mu      sync.Mutex
	path    string
	current Status
	logf    func(string, ...any)
	// children and ports are each address's client's, by the address's name.
	children map[string][]int
	ports    map[string][]int
}

// newStatusFile starts each address the configuration wants as starting, and the other as off.
func newStatusFile(dir string, config Config, logf func(string, ...any)) *statusFile {
	now := time.Now().UTC()
	current := Status{Provider: config.Provider, State: StateOff, Since: now, PIDs: []int{os.Getpid()}, App: config.AppPort != "", AppState: StateOff, AppSince: now}
	if config.Router {
		current.State = StateStarting
	}
	if current.App {
		current.AppState, current.AppReach = StateStarting, config.reach()
	}
	return &statusFile{path: filepath.Join(dir, "status.json"), logf: logf, current: current, children: map[string][]int{}, ports: map[string][]int{}}
}

func (s *statusFile) update(change func(*Status)) {
	s.mu.Lock()
	defer s.mu.Unlock()
	change(&s.current)
	s.current.Updated = time.Now().UTC()
	s.write()
}

// change updates one address, noting when its state moved.
func (s *statusFile) change(side endpointSide, change func(*Endpoint)) {
	s.update(func(status *Status) {
		endpoint := side.get(status)
		before := endpoint.State
		change(&endpoint)
		if endpoint.State != before {
			endpoint.Since = time.Now().UTC()
			s.logf("%s is %s", side.name, endpoint.State)
		}
		side.set(status, endpoint)
	})
}

func (s *statusFile) endpoint(side endpointSide) Endpoint {
	status := s.read()
	return side.get(&status)
}

// clients records the processes and ports of one address's client, and lists everyone's.
func (s *statusFile) clients(side endpointSide, pids, ports []int) {
	s.update(func(status *Status) {
		s.children[side.name], s.ports[side.name] = pids, ports
		all := []int{os.Getpid()}
		var open []int
		for _, name := range []string{routerSide.name, appSide.name} {
			all = append(all, s.children[name]...)
			open = append(open, s.ports[name]...)
		}
		sort.Ints(all)
		sort.Ints(open)
		status.PIDs, status.Ports = all, open
	})
}

func (s *statusFile) read() Status {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.current
}

func (s *statusFile) write() {
	body, err := json.Marshal(s.current)
	if err != nil {
		return
	}
	scratch := s.path + ".tmp"
	if err := os.WriteFile(scratch, body, 0o600); err != nil {
		s.logf("the status file: %v", err)
		return
	}
	if err := replaceFile(scratch, s.path); err != nil {
		s.logf("the status file: %v", err)
	}
}

// replaceFile renames from over to, waiting out a reader that holds to open. On Windows a reader
// that opened the file without sharing its deletion (os.ReadFile does not) makes the rename fail
// with "Access is denied" until it closes it, and the launcher reads this file while tunneld writes
// it: a state lost that way stayed lost until the next change, which for a failure needing a
// person may never come. A read takes microseconds; a second is far more than one needs.
func replaceFile(from, to string) error {
	deadline := time.Now().Add(time.Second)
	for {
		err := os.Rename(from, to)
		if err == nil || !heldByReader(err) || time.Now().After(deadline) {
			return err
		}
		time.Sleep(5 * time.Millisecond)
	}
}
