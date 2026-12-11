package main

// The app's front: the whole native app, through an address of its own.
//
// It is apart from the router on purpose, and the router still has never heard of it. Pages an agent
// wrote are served under the router's /s/, and on the app's origin they would ride the operator's
// cookie, so the app never shares an origin with them: a second address, and this second handler, which
// knows one port, the host's remote door, and no other. The remote door is not the app's own port
// either: the host behind it accepts only a remote session's cookie, refuses what must stay on this
// computer, and refuses everything while remote access is off. This front adds nothing to what the app
// may do and takes nothing a request needs: everything passes, WebSockets and event streams included,
// and a file of tens of megabytes streams through rather than waiting here.
//
// What it does decide is who is asking. The provider's word for the visitor goes down as the one
// X-Forwarded-For, and whatever the visitor wrote in a header of that kind is gone first, so the host's
// sign-in throttle counts the address it should. ThroughHeader goes on every request, which the host
// reads as "not this computer", however local the socket's peer looks.

import (
	"context"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"strings"
	"sync/atomic"
	"time"
)

const (
	// appInFlightLimit and appPerVisitorLimit bound what the front holds open. The app keeps event
	// streams and terminals open for as long as a page is, so these are far above what one phone holds,
	// and there only so that a stranger at the sign-in page cannot hold every connection there is.
	appInFlightLimit   = 1024
	appPerVisitorLimit = 256

	notTheApp = "Nothing here. Agent links and shared services have an address of their own.\n"
)

// routerPrefixes are what the router serves. Never through here: a page an agent wrote, on the app's
// origin, would ride the operator's cookie. The host refuses them too; this holds if it ever does not.
var routerPrefixes = []string{"/a", "/s", "/v", "/share"}

// AppFront is an http.Handler for the app's address. Probe is a path only this process knows, by which
// it checks that the app's address answers.
type AppFront struct {
	App     *url.URL
	Probe   string
	Visitor VisitorOf

	proxy *httputil.ReverseProxy
	gate  *gate
	// nameless: see Router.
	nameless atomic.Bool
}

// NewAppFront is the front of the host's remote door on one loopback port.
func NewAppFront(appPort, probe string, visitor VisitorOf) *AppFront {
	front := &AppFront{
		App:     &url.URL{Scheme: "http", Host: net.JoinHostPort("127.0.0.1", appPort)},
		Probe:   probe,
		Visitor: visitor,
		gate:    newGate(appInFlightLimit, appPerVisitorLimit),
	}
	front.proxy = &httputil.ReverseProxy{
		Rewrite: func(pr *httputil.ProxyRequest) {
			visitor, _ := pr.In.Context().Value(visitorKey{}).(string)
			pr.SetURL(front.App)
			// The name the visitor used: the host compares Origin with Host before it lets a page change
			// anything, and builds the app's links from it.
			pr.Out.Host = pr.In.Host
			for name := range pr.Out.Header {
				if appStrippedHeader(name) {
					delete(pr.Out.Header, name)
				}
			}
			pr.Out.Header.Set(ThroughHeader, "1")
			pr.Out.Header.Set("X-Forwarded-Proto", "https")
			if visitor != "" {
				pr.Out.Header.Set("X-Forwarded-For", visitor)
			}
		},
		ModifyResponse: func(answer *http.Response) error {
			answer.Header.Del("Server")
			return nil
		},
		Transport: &http.Transport{
			Proxy:              nil, // an operator's HTTP_PROXY must not carry visitors anywhere
			DisableCompression: true,
			MaxIdleConns:       32,
			IdleConnTimeout:    30 * time.Second,
		},
		FlushInterval: -1, // an event stream goes out as it is written
		ErrorLog:      log.New(io.Discard, "", 0),
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			// Never with the error: it names the local port.
			if errors.Is(err, context.Canceled) {
				return
			}
			w.Header().Set("Retry-After", "10")
			http.Error(w, "The app is not answering at the moment.", http.StatusBadGateway)
		},
	}
	return front
}

// appStrippedHeader is every header that says who forwarded a request or from where, whatever its
// spelling. The router's list, and any X-Forwarded- name besides: the host behind this trusts the one
// this front writes, and a visitor's own would otherwise sit beside it.
func appStrippedHeader(name string) bool {
	folded := strings.ReplaceAll(strings.ToLower(name), "_", "-")
	return strippedHeader(name) || strings.HasPrefix(folded, "x-forwarded-")
}

func routerPath(path string) bool {
	lower := strings.ToLower(path)
	for _, prefix := range routerPrefixes {
		if lower == prefix || strings.HasPrefix(lower, prefix+"/") {
			return true
		}
	}
	return false
}

func (f *AppFront) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if f.Probe != "" && r.URL.Path == f.Probe {
		w.WriteHeader(http.StatusNoContent)
		return
	}
	if routerPath(r.URL.Path) {
		refuse(w, http.StatusNotFound, notTheApp)
		return
	}
	visitor := ""
	if f.Visitor != nil {
		visitor = f.Visitor(r)
	}
	if visitor == "" {
		f.nameless.Store(true)
	}
	if !f.gate.hold("", visitor) {
		w.Header().Set("Retry-After", "10")
		refuse(w, http.StatusServiceUnavailable, "Too many connections.\n")
		return
	}
	defer f.gate.release("", visitor)
	f.proxy.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), visitorKey{}, visitor)))
}

// Server wraps the front for a listener. No read or write deadline past the headers: an upload of a large
// file and an event stream both take as long as they take. No access log: a share link is in a path.
func (f *AppFront) Server(connContext func(context.Context, net.Conn) context.Context) *http.Server {
	return &http.Server{
		Handler:           f,
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       120 * time.Second,
		MaxHeaderBytes:    32 << 10,
		ErrorLog:          log.New(io.Discard, "", 0),
		ConnContext:       connContext,
	}
}

func (f *AppFront) probePath() string { return f.Probe }
func (f *AppFront) namesNobody() bool { return f.nameless.Load() }
