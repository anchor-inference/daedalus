package main

// A provider is one way of getting a public address. Adding one is writing this interface and a line
// in newProviders; nothing else here, in the launcher or in the host knows how any of them works.
//
// A daemon may hold two addresses through one provider: the router's, and the app's, which is its own
// origin so that what an agent wrote under the router's never runs beside the operator's cookie. Each
// has a provider value of its own, so that one address's client failing or starting again leaves the
// other's alone: a quick tunnel started again comes back with a new name.

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"regexp"
	"strconv"
	"time"
)

// Provider holds one public address for as long as Run runs.
type Provider interface {
	// Visitor is how this provider states who connected.
	Visitor() VisitorOf
	// NeedsLocalPort is true of a client that dials, and so needs what it shows on a loopback port. One
	// that hands connections over serves it itself and leaves no port open at all.
	NeedsLocalPort() bool
	// Run opens the tunnel, reports through t, and returns when ctx ends or the tunnel is lost.
	Run(ctx context.Context, t *Tunnel) error
	// Connected says whether the client holds a connection this moment, which is what tells the truth
	// after a sleep: a process that is running proves nothing.
	Connected(ctx context.Context) bool
}

// prover is a provider whose address the open internet cannot reach, and which proves it its own way.
type prover interface {
	Prove(ctx context.Context, url string) bool
}

// Tunnel is what a provider is given to work with, and how it reports.
type Tunnel struct {
	// Front is http://127.0.0.1:<port>, for a client that dials: the router, or the app's front.
	Front string
	// Serve hands a listener to the same, for a client that hands over connections.
	Serve func(net.Listener) error
	// Up says what the public address is. Called again if it changes.
	Up func(address string)
	// SignIn asks the operator to open a page.
	SignIn func(url string)
	// Child records a client process, so it can be told from a stranger's.
	Child func(pid int)
	// Port records a loopback port a client opened for itself, which the host seals from the agent.
	Port func(port string)
	// Dir is this daemon's private folder.
	Dir string
	// Logf logs. Nothing passed here may hold a path, a token or a whole line of a client's output.
	Logf func(string, ...any)
}

// Failure is a tunnel that will not come up by trying again now. Fatal ones wait for a person.
type Failure struct {
	Code   string
	Detail string
	Fatal  bool
}

func (f *Failure) Error() string { return f.Code + ": " + f.Detail }

func fatal(code, format string, args ...any) *Failure {
	return &Failure{Code: code, Detail: fmt.Sprintf(format, args...), Fatal: true}
}

func failureOf(err error) *Failure {
	var failure *Failure
	if errors.As(err, &failure) {
		return failure
	}
	return &Failure{Code: CodeOther, Detail: err.Error()}
}

// Config is config.json, which the launcher writes. Secrets are in another file, and the only fields
// here that name a place outside this daemon are the program to run and the operator's own server.
type Config struct {
	Provider string `json:"provider"`
	// Router says the router's address is wanted: agent links and shared services.
	Router       bool   `json:"router"`
	DoorPort     string `json:"door_port"`
	ServicesPort string `json:"services_port"`
	// AppPort is the host's remote door, which the app's front alone knows; empty when no app is wanted.
	AppPort string `json:"app_port,omitempty"`
	// AppReach is ReachTailnet or ReachPublic.
	AppReach string `json:"app_reach,omitempty"`
	// Binary is the client program for a provider that has one.
	Binary string `json:"binary,omitempty"`
	// FrpServer is host:port of the operator's frps, and FrpDomain the name it serves.
	FrpServer string `json:"frp_server,omitempty"`
	FrpDomain string `json:"frp_domain,omitempty"`
}

// Secrets is secrets.json, 0600, in a folder the agent's policy seals whole. Read from a file and never
// from an argument or the environment, which any process of this user can list.
type Secrets struct {
	NgrokToken string `json:"ngrok_token,omitempty"`
	FrpToken   string `json:"frp_token,omitempty"`
}

// reach is the app's reach, the narrower one when none was said: an address the operator did not ask to
// be public is not made so by a field left out.
func (c Config) reach() string {
	if c.AppReach == ReachPublic {
		return ReachPublic
	}
	return ReachTailnet
}

// newProviders is a provider for the router's address and another for the app's. Tailscale's two share
// one node: one sign-in, one name, two ports.
func newProviders(config Config, secrets Secrets, dir string) (router, app Provider, err error) {
	switch config.Provider {
	case "ngrok":
		router = &ngrok{binary: config.Binary, token: secrets.NgrokToken, dir: dir}
		app = &ngrok{binary: config.Binary, token: secrets.NgrokToken, dir: dir, app: true}
	case "tailscale":
		node := &tailnetNode{dir: dir}
		router = &tailscale{node: node}
		app = &tailscale{node: node, app: true, tailnetOnly: config.reach() == ReachTailnet}
	case "cloudflare":
		router = &cloudflare{binary: config.Binary, dir: dir}
		app = &cloudflare{binary: config.Binary, dir: dir, app: true}
	case "frp":
		router = &frp{binary: config.Binary, server: config.FrpServer, domain: config.FrpDomain, token: secrets.FrpToken, dir: dir}
		app = &frp{binary: config.Binary, server: config.FrpServer, domain: config.FrpDomain, token: secrets.FrpToken, dir: dir, app: true}
	default:
		return nil, nil, fatal(CodeNotConfigured, "no provider named %q", config.Provider)
	}
	if config.reach() == ReachTailnet && config.Provider != "tailscale" {
		// Every other provider's address is on the open internet. Said rather than quietly made public.
		app = refusing{fatal(CodeTailnetNeedsTailscale, "only Tailscale can keep the app inside a tailnet")}
	}
	return router, app, nil
}

// refusing is a provider that cannot do what was asked, and says so each time it is started.
type refusing struct{ failure *Failure }

func (r refusing) Visitor() VisitorOf                 { return nil }
func (r refusing) NeedsLocalPort() bool               { return false }
func (r refusing) Run(context.Context, *Tunnel) error { return r.failure }
func (r refusing) Connected(context.Context) bool     { return false }

// freeLoopbackPort asks the system for a port a client's local API can sit on. The small race with a
// program that takes it first ends in the client failing to start, and the next start asks again.
func freeLoopbackPort() (string, error) {
	held, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return "", err
	}
	defer held.Close()
	return strconv.Itoa(held.Addr().(*net.TCPAddr).Port), nil
}

var localAPI = &http.Client{Timeout: 3 * time.Second, Transport: &http.Transport{Proxy: nil, DisableKeepAlives: true}}

// redactions keep a client's output safe to keep. Paths hold invites, and nothing else in a line of
// theirs is worth a secret in a log that the operator may paste into an issue.
var redactions = []*regexp.Regexp{
	regexp.MustCompile(`/[as]/[^\s"']+`),
	regexp.MustCompile(`[A-Za-z0-9_=-]{32,}`),
}

func redactLine(line string) string {
	for _, pattern := range redactions {
		line = pattern.ReplaceAllString(line, "…")
	}
	return line
}
