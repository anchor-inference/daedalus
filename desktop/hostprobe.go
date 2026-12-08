package main

// Host probe: measure the Claude Code and Codex request shapes from the CLIs installed on this
// machine, for the key proxy.
//
// The Linux key-proxy sidecar can execute a Linux CLI. A macOS or Windows container cannot execute
// the host's Mach-O or PE binary, so in those installations the launcher — which is native — runs
// the same measurement here and writes the result where compose can mount it. The CLI gets a fake
// token and a temporary home; a loopback TLS endpoint presents itself as the vendor's host, so the
// request never leaves the machine and no real login is used. The child's environment is rebuilt
// from an allowlist, not inherited: the launcher itself may hold provider keys.

import (
	"bufio"
	"crypto/rand"
	"crypto/rsa"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/base64"
	"encoding/json"
	"encoding/pem"
	"fmt"
	"io"
	"math/big"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strings"
	"sync"
	"time"
)

const (
	hostProbeTimeout = 30 * time.Second
	hostProbeEvery   = 6 * time.Hour
	probeToken       = "sk-ant-oat-local-profile-probe"
)

var (
	claudeUserAgent = regexp.MustCompile(`^claude-cli/(\d+(?:\.\d+){1,3}) \(external, ([^)]+)\)$`)
	codexUserAgent  = regexp.MustCompile(`^(?P<originator>[^/]+)/(?P<version>\d+(?:\.\d+){1,3}) (?P<platform>\([^)]*\))(?: (?P<rest>.*))?$`)
)

type hostProbe struct {
	paths  Paths
	logf   func(string, ...any)
	stop   chan struct{}
	closed sync.Once
}

type probeProfile struct {
	Schema     int               `json:"schema"`
	Client     string            `json:"client"`
	MeasuredAt float64           `json:"measured_at"`
	Source     string            `json:"source"`
	Fields     map[string]string `json:"fields"`
}

type probeRequest struct {
	line    string
	headers http.Header
	body    []byte
}

func (r probeRequest) header(name string) string {
	return r.headers.Get(name)
}

// startHostProbe creates the directory and starts the measurement loop. It is safe to call when no
// CLI is installed: each pass says what it could not find and the built-in profile stays in force.
func startHostProbe(p Paths, logf func(string, ...any)) *hostProbe {
	h := &hostProbe{paths: p, logf: logf, stop: make(chan struct{})}
	if err := os.MkdirAll(p.HostProbe, 0o755); err != nil {
		logf("the host probe cannot create %s: %v", p.HostProbe, err)
	}
	go h.loop()
	return h
}

func (h *hostProbe) Close() {
	h.closed.Do(func() { close(h.stop) })
}

func (h *hostProbe) loop() {
	h.measure()
	ticker := time.NewTicker(hostProbeEvery)
	defer ticker.Stop()
	for {
		select {
		case <-h.stop:
			return
		case <-ticker.C:
			h.measure()
		}
	}
}

func (h *hostProbe) measure() {
	if bin, err := findCLI("claude"); err != nil {
		h.logf("host probe: Claude Code is not on PATH: %v", err)
	} else if fields, err := probeClaude(bin); err != nil {
		h.logf("host probe: could not measure Claude Code: %v", err)
	} else if err := h.write("claude", fields); err != nil {
		h.logf("host probe: could not save the Claude Code profile: %v", err)
	} else {
		h.logf("host probe: measured Claude Code %s locally", fields["version"])
	}
	if bin, err := findCLI("codex"); err != nil {
		h.logf("host probe: Codex is not on PATH: %v", err)
	} else if fields, err := probeCodex(bin); err != nil {
		h.logf("host probe: could not measure Codex: %v", err)
	} else if err := h.write("codex", fields); err != nil {
		h.logf("host probe: could not save the Codex profile: %v", err)
	} else {
		h.logf("host probe: measured Codex %s locally", fields["version"])
	}
}

func (h *hostProbe) write(client string, fields map[string]string) error {
	body, err := json.MarshalIndent(probeProfile{
		Schema:     1,
		Client:     client,
		MeasuredAt: float64(time.Now().UnixNano()) / 1e9,
		Source:     "host-probe",
		Fields:     fields,
	}, "", " ")
	if err != nil {
		return err
	}
	body = append(body, '\n')
	path := filepath.Join(h.paths.HostProbe, client+".json")
	temporary := path + ".tmp"
	if err := os.WriteFile(temporary, body, 0o644); err != nil {
		return err
	}
	if err := os.Rename(temporary, path); err == nil {
		return nil
	}
	// Windows cannot replace a file in one rename through every filesystem; the profile is a cache,
	// not a transaction, so removing the old one and trying again is enough.
	_ = os.Remove(path)
	return os.Rename(temporary, path)
}

var lookPathMu sync.Mutex

func findCLI(name string) (string, error) {
	if path, err := exec.LookPath(name); err == nil {
		return path, nil
	}
	path := os.Getenv("PATH")
	for _, dir := range cliDirs() {
		if dir != "" {
			path = dir + string(os.PathListSeparator) + path
		}
	}
	lookPathMu.Lock()
	defer lookPathMu.Unlock()
	old := os.Getenv("PATH")
	if err := os.Setenv("PATH", path); err != nil {
		return "", err
	}
	defer os.Setenv("PATH", old)
	if found, err := exec.LookPath(name); err == nil {
		return found, nil
	}
	return "", fmt.Errorf("%s is not in PATH", name)
}

func cliDirs() []string {
	home, _ := os.UserHomeDir()
	dirs := []string{
		filepath.Join(home, ".local", "bin"),
		filepath.Join(home, ".claude", "local"),
		"/opt/homebrew/bin",
		"/usr/local/bin",
		"/usr/bin",
		"/bin",
	}
	if runtime.GOOS == "windows" {
		local := os.Getenv("LOCALAPPDATA")
		appdata := os.Getenv("APPDATA")
		dirs = append(dirs,
			filepath.Join(local, "Programs", "claude"),
			filepath.Join(appdata, "npm"),
			filepath.Join(local, "pnpm"),
			filepath.Join(home, ".local", "bin"),
		)
	}
	if matches, err := filepath.Glob(filepath.Join(home, ".nvm", "versions", "node", "*", "bin")); err == nil {
		sort.Sort(sort.Reverse(sort.StringSlice(matches)))
		dirs = append(dirs, matches...)
	}
	return dirs
}

func probeEnv(home, proxyURL, caPath string, codex bool) []string {
	keep := map[string]bool{
		"PATH": true, "SYSTEMROOT": true, "SYSTEMDRIVE": true, "COMSPEC": true, "PATHEXT": true,
		"LANG": true, "LC_ALL": true, "LC_CTYPE": true, "SHELL": true,
	}
	env := []string{}
	for _, entry := range os.Environ() {
		key, _, ok := strings.Cut(entry, "=")
		if ok && keep[strings.ToUpper(key)] {
			env = append(env, entry)
		}
	}
	path := os.Getenv("PATH")
	for _, dir := range cliDirs() {
		if dir != "" {
			path = dir + string(os.PathListSeparator) + path
		}
	}
	env = append(env,
		"PATH="+path,
		"HOME="+home,
		"USERPROFILE="+home,
		"HOMEDRIVE="+filepath.VolumeName(home),
		"HOMEPATH="+strings.TrimPrefix(home, filepath.VolumeName(home)),
		"TMPDIR="+home,
		"TEMP="+home,
		"TMP="+home,
		"HTTPS_PROXY="+proxyURL,
		"https_proxy="+proxyURL,
		"HTTP_PROXY="+proxyURL,
		"http_proxy="+proxyURL,
		"ALL_PROXY="+proxyURL,
		"NO_PROXY=127.0.0.1,localhost",
		"TERM=xterm-256color",
	)
	if codex {
		env = append(env,
			"CODEX_HOME="+filepath.Join(home, "codex"),
			"SSL_CERT_FILE="+caPath,
			"CODEX_CA_CERTIFICATE="+caPath,
			"CODEX_DISABLE_UPDATE_CHECK=1",
		)
	} else {
		env = append(env,
			"CLAUDE_CODE_OAUTH_TOKEN="+probeToken,
			"NODE_TLS_REJECT_UNAUTHORIZED=0",
			"DISABLE_TELEMETRY=1",
			"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
			"CLAUDE_CODE_DISABLE_AUTOUPDATER=1",
			"DISABLE_AUTOUPDATER=1",
		)
	}
	return env
}

func probeClaude(binary string) (map[string]string, error) {
	work, err := os.MkdirTemp("", "daedalus-claude-probe-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(work)
	proxy, err := newCaptureProxy([]string{"api.anthropic.com"})
	if err != nil {
		return nil, err
	}
	defer proxy.Close()
	req, err := runHostProbe(binary, []string{"-p", "hi"}, probeEnv(work, proxy.url(), proxy.caFile, false), hostProbeTimeout, func(r probeRequest) bool {
		return strings.HasPrefix(r.line, "POST /v1/messages")
	}, proxy.requests)
	if err != nil {
		return nil, err
	}
	return claudeProfile(req)
}

func claudeProfile(req probeRequest) (map[string]string, error) {
	match := claudeUserAgent.FindStringSubmatch(req.header("User-Agent"))
	if match == nil {
		return nil, fmt.Errorf("the request has no Claude Code User-Agent")
	}
	fields := map[string]string{
		"version":                   match[1],
		"stainless_package_version": req.header("X-Stainless-Package-Version"),
		"stainless_runtime_version": req.header("X-Stainless-Runtime-Version"),
		"stainless_os":              req.header("X-Stainless-OS"),
		"stainless_arch":            req.header("X-Stainless-Arch"),
		"betas":                     req.header("anthropic-beta"),
	}
	for name, value := range fields {
		if strings.TrimSpace(value) == "" {
			return nil, fmt.Errorf("the request has no %s", name)
		}
	}
	return fields, nil
}

func probeCodex(binary string) (map[string]string, error) {
	work, err := os.MkdirTemp("", "daedalus-codex-probe-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(work)
	codexHome := filepath.Join(work, "codex")
	if err := os.MkdirAll(codexHome, 0o700); err != nil {
		return nil, err
	}
	if err := os.WriteFile(filepath.Join(codexHome, "auth.json"), []byte(fakeCodexAuth()), 0o600); err != nil {
		return nil, err
	}
	proxy, err := newCaptureProxy([]string{"chatgpt.com", "auth.openai.com", "api.openai.com"})
	if err != nil {
		return nil, err
	}
	defer proxy.Close()
	req, err := runHostProbe(binary, []string{"exec", "--skip-git-repo-check", "--json", "hi"}, probeEnv(work, proxy.url(), proxy.caFile, true), hostProbeTimeout, func(r probeRequest) bool {
		return strings.TrimSpace(r.header("originator")) != ""
	}, proxy.requests)
	if err != nil {
		return nil, err
	}
	return codexProfile(req)
}

func codexProfile(req probeRequest) (map[string]string, error) {
	match := codexUserAgent.FindStringSubmatch(req.header("User-Agent"))
	if match == nil {
		return nil, fmt.Errorf("the request has no Codex User-Agent")
	}
	version, originator, platform, rest := match[2], match[1], match[3], strings.TrimSpace(match[4])
	if header := strings.TrimSpace(req.header("originator")); header != "" {
		originator = header
	}
	rest = regexp.MustCompile(`\s*\(`+regexp.QuoteMeta(originator)+`;\s*`+regexp.QuoteMeta(version)+`\)\s*$`).ReplaceAllString(rest, "")
	if rest == "" {
		rest = "unknown"
	}
	return map[string]string{
		"version":    version,
		"originator": originator,
		"mode":       originator,
		"platform":   platform,
		"terminal":   rest,
	}, nil
}

func fakeCodexAuth() string {
	encode := func(value any) string {
		body, _ := json.Marshal(value)
		return base64.RawURLEncoding.EncodeToString(body)
	}
	token := encode(map[string]any{"alg": "none", "typ": "JWT"}) + "." +
		encode(map[string]any{"exp": 4102444800, "email": "probe@example.invalid"}) + ".sig"
	auth := map[string]any{
		"OPENAI_API_KEY": nil,
		"tokens": map[string]any{
			"id_token": token, "access_token": token, "refresh_token": "local-probe", "account_id": "local-probe",
		},
		"last_refresh": "2026-01-01T00:00:00Z",
	}
	body, _ := json.Marshal(auth)
	return string(body)
}

func runHostProbe(binary string, args, env []string, timeout time.Duration, accept func(probeRequest) bool, requests <-chan probeRequest) (probeRequest, error) {
	cmd := probeCommand(binary, args)
	cmd.Dir = ""
	cmd.Env = env
	cmd.Stdin, cmd.Stdout, cmd.Stderr = nil, io.Discard, io.Discard
	if err := cmd.Start(); err != nil {
		return probeRequest{}, err
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	for {
		select {
		case req := <-requests:
			if accept(req) {
				_ = cmd.Process.Kill()
				<-done
				return req, nil
			}
		case <-timer.C:
			_ = cmd.Process.Kill()
			<-done
			return probeRequest{}, fmt.Errorf("the CLI sent no matching request within %s", timeout)
		case <-done:
			return probeRequest{}, fmt.Errorf("the CLI exited before sending a request")
		}
	}
}

func probeCommand(binary string, args []string) *exec.Cmd {
	lower := strings.ToLower(binary)
	if runtime.GOOS == "windows" && (strings.HasSuffix(lower, ".cmd") || strings.HasSuffix(lower, ".bat")) {
		return exec.Command("cmd.exe", append([]string{"/c", binary}, args...)...)
	}
	return exec.Command(binary, args...)
}

type captureProxy struct {
	listener net.Listener
	tls      *tls.Config
	requests chan probeRequest
	caFile   string
	dir      string
	once     sync.Once
}

func newCaptureProxy(hosts []string) (*captureProxy, error) {
	dir, err := os.MkdirTemp("", "daedalus-probe-tls-")
	if err != nil {
		return nil, err
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		os.RemoveAll(dir)
		return nil, err
	}
	caPath, cert, err := makeProbeCertificate(dir, hosts)
	if err != nil {
		listener.Close()
		os.RemoveAll(dir)
		return nil, err
	}
	p := &captureProxy{
		listener: listener,
		tls:      &tls.Config{Certificates: []tls.Certificate{cert}, MinVersion: tls.VersionTLS12},
		requests: make(chan probeRequest, 32),
		caFile:   caPath,
		dir:      dir,
	}
	go p.serve()
	return p, nil
}

func (p *captureProxy) url() string {
	return "http://" + p.listener.Addr().String()
}

func (p *captureProxy) Close() {
	p.once.Do(func() {
		p.listener.Close()
		os.RemoveAll(p.dir)
	})
}

func (p *captureProxy) serve() {
	for {
		conn, err := p.listener.Accept()
		if err != nil {
			return
		}
		go p.handle(conn)
	}
}

func (p *captureProxy) handle(conn net.Conn) {
	defer conn.Close()
	reader := bufio.NewReader(conn)
	line, err := reader.ReadString('\n')
	if err != nil {
		return
	}
	host := ""
	fields := strings.Fields(line)
	if len(fields) >= 2 {
		host = strings.Split(fields[1], ":")[0]
	}
	for {
		header, err := reader.ReadString('\n')
		if err != nil || header == "\r\n" || header == "\n" {
			break
		}
	}
	if !allowedProbeHost(host) {
		_, _ = io.WriteString(conn, "HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
		return
	}
	if _, err := io.WriteString(conn, "HTTP/1.1 200 Connection established\r\n\r\n"); err != nil {
		return
	}
	secure := tls.Server(conn, p.tls)
	if err := secure.Handshake(); err != nil {
		return
	}
	req, err := http.ReadRequest(bufio.NewReader(secure))
	if err != nil {
		return
	}
	body, _ := io.ReadAll(io.LimitReader(req.Body, 4<<20))
	captured := probeRequest{line: req.Method + " " + req.URL.RequestURI() + " " + req.Proto, headers: req.Header.Clone(), body: body}
	select {
	case p.requests <- captured:
	default:
	}
	response := `{"type":"error","error":{"type":"authentication_error","message":"local probe"}}`
	_, _ = io.WriteString(secure, "HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: "+fmt.Sprint(len(response))+"\r\n\r\n"+response)
}

func allowedProbeHost(host string) bool {
	switch strings.ToLower(host) {
	case "api.anthropic.com", "chatgpt.com", "auth.openai.com", "api.openai.com":
		return true
	}
	return false
}

func makeProbeCertificate(dir string, hosts []string) (string, tls.Certificate, error) {
	caKey, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		return "", tls.Certificate{}, err
	}
	now := time.Now()
	ca := &x509.Certificate{
		SerialNumber:          big.NewInt(now.UnixNano()),
		Subject:               pkix.Name{CommonName: "Daedalus local profile probe CA"},
		NotBefore:             now.Add(-24 * time.Hour),
		NotAfter:              now.Add(48 * time.Hour),
		IsCA:                  true,
		BasicConstraintsValid: true,
		KeyUsage:              x509.KeyUsageCertSign | x509.KeyUsageDigitalSignature,
	}
	caDER, err := x509.CreateCertificate(rand.Reader, ca, ca, &caKey.PublicKey, caKey)
	if err != nil {
		return "", tls.Certificate{}, err
	}
	serverKey, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		return "", tls.Certificate{}, err
	}
	server := &x509.Certificate{
		SerialNumber: big.NewInt(now.UnixNano() + 1),
		Subject:      pkix.Name{CommonName: "api.anthropic.com"},
		NotBefore:    now.Add(-24 * time.Hour),
		NotAfter:     now.Add(48 * time.Hour),
		KeyUsage:     x509.KeyUsageDigitalSignature | x509.KeyUsageKeyEncipherment,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		DNSNames:     hosts,
	}
	serverDER, err := x509.CreateCertificate(rand.Reader, server, ca, &serverKey.PublicKey, caKey)
	if err != nil {
		return "", tls.Certificate{}, err
	}
	caPEM := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: caDER})
	keyPEM := pem.EncodeToMemory(&pem.Block{Type: "RSA PRIVATE KEY", Bytes: x509.MarshalPKCS1PrivateKey(serverKey)})
	cert, err := tls.X509KeyPair(pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: serverDER}), keyPEM)
	if err != nil {
		return "", tls.Certificate{}, err
	}
	path := filepath.Join(dir, "ca.pem")
	if err := os.WriteFile(path, caPEM, 0o600); err != nil {
		return "", tls.Certificate{}, err
	}
	return path, cert, nil
}
