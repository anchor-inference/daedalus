package main

// Tailscale Funnel through tsnet: a Tailscale node inside this program, under the operator's own
// account, so there is no client to install and the operator's own Tailscale, if they have one, is left
// alone. Tailscale publishes tsnet to be embedded ("a library that lets you embed Tailscale inside a Go
// program", BSD-3-Clause), which is what sets it apart from the other vendors' clients here.
//
// Nothing is decrypted on the way: the certificate is this node's, so TLS ends in this process. The
// visitor comes from the Funnel connection itself and not from a header, and no port is opened on this
// machine at all, because connections are handed straight to the router.
//
// The app's address is the same node on port 8443, one of the three Funnel serves: one sign-in and one
// name, and an origin apart from the router's because the port differs. Kept inside the tailnet, which is
// the reach the settings recommend, it is a plain TLS listener on the tailnet with no Funnel at all: only
// the operator's own devices reach it, over WireGuard, and nothing about it is public.

import (
	"context"
	"crypto/tls"
	"net"
	"net/http"
	"net/netip"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"tailscale.com/client/local"
	"tailscale.com/ipn"
	"tailscale.com/tsnet"
)

const (
	tailnetHostname = "daedalus"
	// appNodePort is the app's port on the node. Funnel serves 443, 8443 and 10000 and nothing else.
	appNodePort = "8443"
)

// tailnetNode is the one tsnet node both addresses use. Each address's provider holds it while it runs;
// it is closed when nobody holds it, or when one that gives it back found it no longer running, which is
// the case a restart is for. Closing it then ends the other address's listener too, which then starts
// again on the new node, as it would have had to anyway.
type tailnetNode struct {
	dir string

	mu         sync.Mutex
	server     *tsnet.Server
	generation int
	holders    int
	// listening takes one listen at a time: ListenFunnel reads the node's serve configuration, adds its
	// port and writes it back, and two at once lose one of the two.
	listening sync.Mutex
}

func (n *tailnetNode) acquire() (*tsnet.Server, int, error) {
	n.mu.Lock()
	defer n.mu.Unlock()
	if n.server == nil {
		server := &tsnet.Server{
			Dir:      filepath.Join(n.dir, "tailscale"),
			Hostname: tailnetHostname,
			UserLogf: func(string, ...any) {},
		}
		if err := server.Start(); err != nil {
			server.Close()
			return nil, 0, err
		}
		n.server = server
		n.generation++
	}
	n.holders++
	return n.server, n.generation, nil
}

func (n *tailnetNode) release(generation int, broken bool) {
	n.mu.Lock()
	defer n.mu.Unlock()
	n.holders--
	if generation != n.generation || n.server == nil {
		return
	}
	if broken || n.holders <= 0 {
		n.server.Close()
		n.server = nil
	}
}

type tailscale struct {
	node *tailnetNode
	// app is the app's address, on appNodePort; tailnetOnly keeps it inside the tailnet.
	app         bool
	tailnetOnly bool

	mu     sync.Mutex
	client *local.Client
	server *tsnet.Server
}

func (ts *tailscale) NeedsLocalPort() bool { return false }

func (ts *tailscale) Visitor() VisitorOf {
	return func(r *http.Request) string {
		visitor, _ := r.Context().Value(funnelVisitorKey{}).(string)
		return visitor
	}
}

type funnelVisitorKey struct{}

// nodeContext notes the visitor on the connection, which is the only place the node states it: a Funnel
// connection carries the visitor's address on the internet, and one from inside the tailnet comes from
// the operator's device's tailnet address.
func nodeContext(ctx context.Context, conn net.Conn) context.Context {
	if secured, ok := conn.(*tls.Conn); ok {
		conn = secured.NetConn()
	}
	if funnel, ok := conn.(*ipn.FunnelConn); ok {
		return context.WithValue(ctx, funnelVisitorKey{}, funnel.Src.Addr().Unmap().String())
	}
	if remote, err := netip.ParseAddrPort(conn.RemoteAddr().String()); err == nil {
		return context.WithValue(ctx, funnelVisitorKey{}, remote.Addr().Unmap().String())
	}
	return ctx
}

func funnelFailure(err error) error {
	text := err.Error()
	switch {
	case strings.Contains(text, "HTTPS must be enabled"), strings.Contains(text, "HTTPS"), strings.Contains(text, "MagicDNS"):
		return fatal(CodeHTTPSOff, "%s", text)
	case strings.Contains(text, "funnel"), strings.Contains(text, "Funnel"):
		return fatal(CodeFunnelOff, "%s", text)
	}
	return err
}

func (ts *tailscale) Run(ctx context.Context, t *Tunnel) error {
	server, generation, err := ts.node.acquire()
	if err != nil {
		return err
	}
	client, err := server.LocalClient()
	if err != nil {
		ts.node.release(generation, true)
		return err
	}
	defer func() {
		// Asked afresh: ctx has ended by now whichever way this run went.
		asked, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		ts.node.release(generation, !running(asked, client))
	}()
	if err := ts.waitForSignIn(ctx, client, t); err != nil {
		return err
	}
	ts.mu.Lock()
	ts.client, ts.server = client, server
	ts.mu.Unlock()
	defer func() {
		ts.mu.Lock()
		ts.client, ts.server = nil, nil
		ts.mu.Unlock()
	}()
	listener, address, err := ts.listen(ctx, server, client)
	if err != nil {
		return err
	}
	defer listener.Close()
	t.Up(address)
	serving := make(chan error, 1)
	go func() { serving <- t.Serve(listener) }()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case err := <-serving:
		return err
	}
}

// listen opens this address's port on the node: the router's on 443 by Funnel, the app's on 8443 by
// Funnel or on the tailnet alone.
func (ts *tailscale) listen(ctx context.Context, server *tsnet.Server, client *local.Client) (net.Listener, string, error) {
	ts.node.listening.Lock()
	defer ts.node.listening.Unlock()
	port := "443"
	if ts.app {
		port = appNodePort
	}
	var listener net.Listener
	var err error
	if ts.tailnetOnly {
		closeFunnel(ctx, server, client, port)
		listener, err = server.ListenTLS("tcp", ":"+port)
	} else {
		listener, err = server.ListenFunnel("tcp", ":"+port, tsnet.FunnelOnly())
	}
	if err != nil {
		return nil, "", funnelFailure(err)
	}
	domains := server.CertDomains()
	if len(domains) == 0 {
		listener.Close()
		return nil, "", fatal(CodeHTTPSOff, "this tailnet gave the node no name to serve")
	}
	address := "https://" + domains[0]
	if port != "443" {
		address += ":" + port
	}
	return listener, address, nil
}

// closeFunnel takes back a Funnel on this port that an earlier run left allowed. A node that ended
// without closing its listener keeps the permission in its serve configuration, and an app the operator
// now keeps inside the tailnet must not still be named as reachable from outside.
func closeFunnel(ctx context.Context, server *tsnet.Server, client *local.Client, port string) {
	config, err := client.GetServeConfig(ctx)
	if err != nil || config == nil || len(config.AllowFunnel) == 0 {
		return
	}
	changed := false
	for _, domain := range server.CertDomains() {
		key := ipn.HostPort(domain + ":" + port)
		if config.AllowFunnel[key] {
			delete(config.AllowFunnel, key)
			changed = true
		}
	}
	if changed {
		_ = client.SetServeConfig(ctx, config)
	}
}

// waitForSignIn asks the node until it is signed in, handing the operator the page when one is needed.
func (ts *tailscale) waitForSignIn(ctx context.Context, client *local.Client, t *Tunnel) error {
	for {
		status, err := client.StatusWithoutPeers(ctx)
		if err != nil && ctx.Err() != nil {
			return ctx.Err()
		}
		if err == nil {
			if status.BackendState == ipn.Running.String() {
				return nil
			}
			if status.AuthURL != "" {
				t.SignIn(status.AuthURL)
			}
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(time.Second):
		}
	}
}

func (ts *tailscale) Connected(ctx context.Context) bool {
	ts.mu.Lock()
	client := ts.client
	ts.mu.Unlock()
	return client != nil && running(ctx, client)
}

func running(ctx context.Context, client *local.Client) bool {
	status, err := client.StatusWithoutPeers(ctx)
	if err != nil {
		return false
	}
	// Not Self.Online: nothing promises a node hears that about itself, and a tunnel called down on a
	// field that stays unset would be restarted for nothing. Whether the address answers is proved
	// from outside after any sleep, whatever this says.
	return status.BackendState == ipn.Running.String()
}

// Prove asks the address through the node itself when it answers only inside the tailnet: this machine
// is not on the tailnet unless the operator's own Tailscale happens to be, and the node can reach its own
// address, as any device of the tailnet would. Its certificate is checked against the name like any other.
func (ts *tailscale) Prove(ctx context.Context, url string) bool {
	if !ts.tailnetOnly {
		return proveAddress(ctx, url)
	}
	ts.mu.Lock()
	server := ts.server
	ts.mu.Unlock()
	if server == nil {
		return false
	}
	self, self6 := server.TailscaleIPs()
	if !self.IsValid() {
		self = self6
	}
	if !self.IsValid() {
		return false
	}
	client := &http.Client{
		Timeout:       proofClient.Timeout,
		CheckRedirect: proofClient.CheckRedirect,
		Transport: &http.Transport{
			Proxy:             nil,
			DisableKeepAlives: true,
			DialContext: func(ctx context.Context, network, address string) (net.Conn, error) {
				_, port, err := net.SplitHostPort(address)
				if err != nil {
					return nil, err
				}
				return server.Dial(ctx, "tcp", net.JoinHostPort(self.String(), port))
			},
		},
	}
	return proveThrough(ctx, client, url)
}
