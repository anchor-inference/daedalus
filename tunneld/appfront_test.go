package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// appRig is the app's front before an upstream standing in for the host's remote door.
func appRig(t *testing.T, visitor VisitorOf) (*upstream, *httptest.Server) {
	t.Helper()
	door := newUpstream(t)
	front := httptest.NewServer(NewAppFront(portOf(t, door.Server), "/.well-known/daedalus-app-probe", visitor))
	t.Cleanup(front.Close)
	return door, front
}

func askFront(t *testing.T, front *httptest.Server, method, path string, header http.Header, body io.Reader) *http.Response {
	t.Helper()
	request, err := http.NewRequest(method, front.URL, body)
	if err != nil {
		t.Fatal(err)
	}
	request.URL.Opaque = path
	if header != nil {
		request.Header = header
	}
	if host := request.Header.Get("Host"); host != "" {
		request.Host = host
	}
	client := http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	answer, err := client.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { answer.Body.Close() })
	return answer
}

func TestTheAppFrontPassesTheWholeAppToTheRemoteDoor(t *testing.T) {
	door, front := appRig(t, nil)
	for _, path := range []string{"/", "/app/", "/api/status", "/api/auth/me", "/ws/terminal", "/c/slug", "/assets/index.js"} {
		answer := askFront(t, front, http.MethodGet, path+"?x=1", nil, nil)
		if answer.StatusCode != http.StatusOK || answer.Header.Get("Server") != "" {
			t.Fatalf("%s: %d, server %q", path, answer.StatusCode, answer.Header.Get("Server"))
		}
		if got := door.last(); got.URL.Path != path || got.URL.RawQuery != "x=1" {
			t.Fatalf("%s arrived as %s", path, got.URL)
		}
	}
	askFront(t, front, http.MethodPost, "/api/remote-access/login", http.Header{"Content-Type": {"application/json"}}, strings.NewReader(`{"password":"p","code":"123456"}`))
	if door.body[len(door.body)-1] != `{"password":"p","code":"123456"}` {
		t.Fatalf("the body: %q", door.body[len(door.body)-1])
	}
}

func TestTheAppFrontKeepsTheHostAndSaysWhoIsAsking(t *testing.T) {
	door, front := appRig(t, func(*http.Request) string { return "203.0.113.9" })
	forged := http.Header{
		"Host":            {"daedalus.tail0000.ts.net:8443"},
		"X-Forwarded-For": {"127.0.0.1"}, "X-Real-Ip": {"127.0.0.1"}, "Forwarded": {"for=127.0.0.1"}, "X-Forwarded-Proto": {"http"},
		"X-Forwarded-Host": {"localhost"}, "X-Forwarded-Port": {"8765"}, "X-Forwarded-Server": {"localhost"}, "X-Forwarded-Ssl": {"off"},
		"True-Client-Ip": {"127.0.0.1"}, "Cf-Connecting-Ip": {"127.0.0.1"}, "X-Daedalus-Through": {"local"}, "X-Daedalus-Token": {"forged"},
		"X_Forwarded_For": {"127.0.0.1"}, "X_Real_Ip": {"127.0.0.1"},
		"Cookie": {"__Host-daedalus_remote=session"}, "Origin": {"https://daedalus.tail0000.ts.net:8443"},
	}
	askFront(t, front, http.MethodGet, "/api/status", forged, nil)
	got := door.last()
	if got.Host != "daedalus.tail0000.ts.net:8443" {
		t.Fatalf("the host compares Origin with Host, and got Host %q", got.Host)
	}
	if v := got.Header.Values("X-Forwarded-For"); len(v) != 1 || v[0] != "203.0.113.9" {
		t.Errorf("X-Forwarded-For: %v", v)
	}
	if v := got.Header.Values(ThroughHeader); len(v) != 1 || v[0] != "1" {
		t.Errorf("%s: %v", ThroughHeader, v)
	}
	if got.Header.Get("X-Forwarded-Proto") != "https" {
		t.Errorf("proto: %q", got.Header.Get("X-Forwarded-Proto"))
	}
	for name := range got.Header {
		folded := strings.ToLower(strings.ReplaceAll(name, "_", "-"))
		switch folded {
		case "x-forwarded-for", "x-forwarded-proto", "x-daedalus-through":
			continue
		}
		if strings.HasPrefix(folded, "x-forwarded-") || strings.HasPrefix(folded, "cf-") || folded == "forwarded" || folded == "x-real-ip" || folded == "true-client-ip" || folded == "x-daedalus-token" {
			t.Errorf("%s survived: %q", name, got.Header.Get(name))
		}
	}
	if got.Header.Get("Cookie") == "" || got.Header.Get("Origin") == "" {
		t.Fatal("a remote session is its cookie, and the host checks the origin")
	}
}

func TestAVisitorNobodyNamedIsNoticedAndNotMadeUp(t *testing.T) {
	door, front := appRig(t, func(*http.Request) string { return "" })
	askFront(t, front, http.MethodGet, "/", http.Header{"X-Forwarded-For": {"198.51.100.7"}}, nil)
	if got := door.last().Header.Get("X-Forwarded-For"); got != "" {
		t.Fatalf("the visitor's own word reached the host: %q", got)
	}
	if door.last().Header.Get(ThroughHeader) == "" {
		t.Fatal("still from outside")
	}
}

func TestTheAppFrontServesNothingOfTheRouters(t *testing.T) {
	door, front := appRig(t, nil)
	for _, path := range []string{"/a/invite", "/s/app/", "/v/token/api/share", "/share/x", "/S/app/", "/a", "/s", "/v", "/share", "/%73/app/"} {
		if answer := askFront(t, front, http.MethodGet, path, nil, nil); answer.StatusCode != http.StatusNotFound {
			t.Errorf("%s answered %d", path, answer.StatusCode)
		}
	}
	if door.count() != 0 {
		t.Fatal("a page an agent wrote would run on the app's origin")
	}
	for _, path := range []string{"/assets/x.js", "/sessions", "/api/a/b", "/shared-with-me"} {
		if answer := askFront(t, front, http.MethodGet, path, nil, nil); answer.StatusCode != http.StatusOK {
			t.Errorf("%s answered %d", path, answer.StatusCode)
		}
	}
}

// The front knows one port. Whatever a request names, a host, a port or an absolute address, it goes there.
func TestTheAppFrontReachesNoOtherPort(t *testing.T) {
	door, front := appRig(t, nil)
	other := newUpstream(t)
	otherAddress := strings.TrimPrefix(other.URL, "http://")
	conn, err := net.Dial("tcp", strings.TrimPrefix(front.URL, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	conn.SetDeadline(time.Now().Add(5 * time.Second))
	reader := bufio.NewReader(conn)
	for _, request := range []string{
		"GET http://" + otherAddress + "/api/status HTTP/1.1\r\nHost: " + otherAddress + "\r\n\r\n",
		"GET /api/status HTTP/1.1\r\nHost: " + otherAddress + "\r\nX-Forwarded-Host: " + otherAddress + "\r\nX-Forwarded-Port: " + portOf(t, other.Server) + "\r\n\r\n",
	} {
		io.WriteString(conn, request)
		answer, err := http.ReadResponse(reader, nil)
		if err != nil {
			t.Fatal(err)
		}
		io.Copy(io.Discard, answer.Body)
		answer.Body.Close()
	}
	if other.count() != 0 || door.count() != 2 {
		t.Fatalf("another port was reached: %d, the door %d", other.count(), door.count())
	}
}

func TestAWebSocketPassesThroughTheAppFront(t *testing.T) {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	seen := make(chan *http.Request, 1)
	go func() {
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		reader := bufio.NewReader(conn)
		request, err := http.ReadRequest(reader)
		if err != nil {
			return
		}
		seen <- request
		io.WriteString(conn, "HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: x\r\n\r\n")
		buffer := make([]byte, 4)
		if _, err := io.ReadFull(reader, buffer); err == nil {
			conn.Write(bytes.ToUpper(buffer))
		}
	}()
	front := httptest.NewServer(NewAppFront(strings.TrimPrefix(listener.Addr().String(), "127.0.0.1:"), "", func(*http.Request) string { return "203.0.113.9" }))
	defer front.Close()
	conn, err := net.Dial("tcp", strings.TrimPrefix(front.URL, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	conn.SetDeadline(time.Now().Add(5 * time.Second))
	io.WriteString(conn, "GET /ws/terminal/t1 HTTP/1.1\r\nHost: phone.example\r\nOrigin: https://phone.example\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Key: x\r\nSec-WebSocket-Version: 13\r\nX-Forwarded-For: 127.0.0.1\r\n\r\n")
	reader := bufio.NewReader(conn)
	answer, err := http.ReadResponse(reader, nil)
	if err != nil || answer.StatusCode != http.StatusSwitchingProtocols {
		t.Fatalf("%v %v", answer, err)
	}
	io.WriteString(conn, "ping")
	back := make([]byte, 4)
	if _, err := io.ReadFull(reader, back); err != nil || string(back) != "PING" {
		t.Fatalf("%q %v", back, err)
	}
	request := <-seen
	if request.Host != "phone.example" || request.Header.Get(ThroughHeader) != "1" || request.Header.Get("X-Forwarded-For") != "203.0.113.9" {
		t.Fatalf("the terminal's socket arrived as %s with %v", request.Host, request.Header)
	}
}

// An event stream is how the app hears a run: a front that held it back would show nothing until the end.
func TestAnEventStreamIsNotHeldBack(t *testing.T) {
	release := make(chan struct{})
	door := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: first\n\n")
		w.(http.Flusher).Flush()
		<-release
		io.WriteString(w, "data: second\n\n")
	}))
	defer door.Close()
	defer close(release)
	front := httptest.NewServer(NewAppFront(portOf(t, door), "", nil))
	defer front.Close()
	answer, err := http.Get(front.URL + "/api/sessions/x/events")
	if err != nil {
		t.Fatal(err)
	}
	defer answer.Body.Close()
	line := make(chan string, 1)
	go func() {
		text, _ := bufio.NewReader(answer.Body).ReadString('\n')
		line <- text
	}()
	select {
	case got := <-line:
		if got != "data: first\n" {
			t.Fatalf("%q", got)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the first event waited for the stream to end")
	}
}

// A file of tens of megabytes goes up whole, with a length and without one.
func TestALargeUploadStreamsThrough(t *testing.T) {
	type received struct {
		size int64
		sum  string
	}
	got := make(chan received, 2)
	door := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		digest := sha256.New()
		size, _ := io.Copy(digest, r.Body)
		got <- received{size, hex.EncodeToString(digest.Sum(nil))}
	}))
	defer door.Close()
	front := httptest.NewServer(NewAppFront(portOf(t, door), "", nil))
	defer front.Close()
	file := bytes.Repeat([]byte("0123456789abcdef"), 40<<20/16)
	want := sha256.Sum256(file)
	for name, body := range map[string]func() io.Reader{
		"with a length": func() io.Reader { return bytes.NewReader(file) },
		"chunked":       func() io.Reader { return io.MultiReader(bytes.NewReader(file)) },
	} {
		answer, err := http.Post(front.URL+"/api/uploads", "application/octet-stream", body())
		if err != nil {
			t.Fatal(err)
		}
		answer.Body.Close()
		if answer.StatusCode != http.StatusOK {
			t.Fatalf("%s: %d", name, answer.StatusCode)
		}
		if r := <-got; r.size != int64(len(file)) || r.sum != hex.EncodeToString(want[:]) {
			t.Fatalf("%s: %d bytes arrived", name, r.size)
		}
	}
}

func TestTheAppFrontsProbeAnswersOnlyHere(t *testing.T) {
	door, front := appRig(t, nil)
	if answer := askFront(t, front, http.MethodGet, "/.well-known/daedalus-app-probe", nil, nil); answer.StatusCode != http.StatusNoContent {
		t.Fatalf("probe: %d", answer.StatusCode)
	}
	if door.count() != 0 {
		t.Fatal("the probe is the front's own")
	}
}

func TestAnAppThatIsDownSaysSoAndNamesNoPort(t *testing.T) {
	door, front := appRig(t, nil)
	port := portOf(t, door.Server)
	door.Close()
	answer := askFront(t, front, http.MethodGet, "/", nil, nil)
	body, _ := io.ReadAll(answer.Body)
	if answer.StatusCode != http.StatusBadGateway || strings.Contains(string(body), port) {
		t.Fatalf("%d: %s", answer.StatusCode, body)
	}
}

func TestOneVisitorCannotHoldEveryConnectionToTheApp(t *testing.T) {
	front := NewAppFront("1", "", nil)
	for i := 0; i < appPerVisitorLimit; i++ {
		if !front.gate.hold("", "203.0.113.9") {
			t.Fatalf("refused at %d", i)
		}
	}
	if front.gate.hold("", "203.0.113.9") {
		t.Fatal("past the limit")
	}
	if !front.gate.hold("", "203.0.113.10") {
		t.Fatal("another visitor must not feel it")
	}
}

// A connection from inside the tailnet names its device, as a Funnel connection names its visitor.
func TestATailnetConnectionNamesItsDevice(t *testing.T) {
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	go func() {
		conn, err := net.Dial("tcp", listener.Addr().String())
		if err == nil {
			defer conn.Close()
			time.Sleep(100 * time.Millisecond)
		}
	}()
	conn, err := listener.Accept()
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	request := httptest.NewRequest(http.MethodGet, "/", nil).WithContext(nodeContext(t.Context(), conn))
	if got := (&tailscale{}).Visitor()(request); got != "127.0.0.1" {
		t.Fatalf("%q", got)
	}
}
