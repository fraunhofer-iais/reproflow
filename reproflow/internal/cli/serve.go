package cli

// `reproflow serve`: run a service node behind a gateway (docs/service_nodes.md).
//
// The node runs like any compiled node (`reproflow run`: same wrapper, options,
// profile, seed, runlog). In addition the core
//   - passes a free 127.0.0.1 port through the variable the service declares,
//   - puts a gateway on --listen in front of it, which answers 503 until the
//     readiness check passes, then forwards, publishes the identity document at
//     /.well-known/reproflow and adds the identity and instance headers to every
//     response (--no-identity: forwards only),
//   - registers the running service so client runs of the same project find it,
//   - on SIGINT/SIGTERM stops the service (SIGTERM to its process group, a kill
//     after a grace period) and writes the runlog.
// It never starts other nodes: clients connect to what runs (`uses`).

import (
	"bufio"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"reproflow/internal/nix"
	"reproflow/internal/runlog"
	"reproflow/internal/service"
	"reproflow/internal/spec"
)

// serveConfig: what `reproflow serve` adds to a run.
type serveConfig struct {
	listen     string // the gateway's address; "" = 127.0.0.1, a free port
	noIdentity bool   // --no-identity: no identity document, no headers
}

// stopGrace: how long a service gets between SIGTERM and the kill.
var stopGrace = 10 * time.Second

type serveSession struct {
	cfg    serveConfig
	svc    spec.Service
	port   int
	listen string
	ln     net.Listener
	srv    *http.Server
	proxy  *httputil.ReverseProxy

	mu         sync.Mutex
	doc        service.Document
	proc       *os.Process
	stopReason string
	readyAfter time.Duration
	started    time.Time

	ready     atomic.Bool
	stopping  atomic.Bool
	logReady  atomic.Bool
	requests  atomic.Int64
	exited    chan struct{}
	signals   chan os.Signal
	logRegexp *regexp.Regexp
	regFile   string
	project   string // registration key: project dir + node
}

func newServeSession(cfg serveConfig, project, nodeName string, node spec.Node) (*serveSession, error) {
	if node.Service == nil {
		return nil, fmt.Errorf("serve: node %q is not a service node (it declares no `service`)", nodeName)
	}
	port, err := freePort()
	if err != nil {
		return nil, err
	}
	addr := cfg.listen
	if addr == "" {
		addr = "127.0.0.1:0"
	}
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		return nil, fmt.Errorf("serve: --listen %s: %w", addr, err)
	}
	s := &serveSession{cfg: cfg, svc: *node.Service, port: port, listen: ln.Addr().String(), ln: ln,
		exited: make(chan struct{}), project: project + "#" + nodeName}
	if node.Service.Ready.Log != "" {
		s.logRegexp = regexp.MustCompile(node.Service.Ready.Log) // validated with the spec
	}
	target, _ := url.Parse("http://127.0.0.1:" + strconv.Itoa(port))
	s.proxy = httputil.NewSingleHostReverseProxy(target)
	s.proxy.FlushInterval = -1 // pass event streams on as they come
	s.proxy.ModifyResponse = func(r *http.Response) error {
		if !s.cfg.noIdentity {
			s.mu.Lock()
			r.Header.Set(service.IdentityHeader, s.doc.Identity)
			r.Header.Set(service.InstanceHeader, s.doc.Instance.RunID)
			s.mu.Unlock()
		}
		return nil
	}
	return s, nil
}

func freePort() (int, error) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return 0, err
	}
	defer ln.Close()
	return ln.Addr().(*net.TCPAddr).Port, nil
}

// env: what the node gets (its port).
func (s *serveSession) env() map[string]string {
	return map[string]string{s.svc.Port.Env: strconv.Itoa(s.port)}
}

func (s *serveSession) readyCheck() string {
	r := s.svc.Ready
	switch {
	case r.HTTP != "":
		return fmt.Sprintf("http %s -> %d", r.HTTP, wantStatus(r))
	case r.TCP:
		return "tcp"
	default:
		return "log /" + r.Log + "/"
	}
}

// start opens the gateway and watches for readiness. Called right before the node starts.
func (s *serveSession) start(what service.What, runID string) {
	s.started = time.Now()
	s.doc = service.NewDocument(what, service.Instance{RunID: runID, StartedAt: s.started.UTC().Format(time.RFC3339),
		ReproflowVersion: runlog.ReproflowVersion})
	s.srv = &http.Server{Handler: http.HandlerFunc(s.serveHTTP), ReadHeaderTimeout: time.Minute}
	go func() { _ = s.srv.Serve(s.ln) }()
	s.signals = make(chan os.Signal, 2)
	signal.Notify(s.signals, syscall.SIGINT, syscall.SIGTERM)
	go func() {
		for sig := range s.signals {
			name := "SIGTERM"
			if sig == syscall.SIGINT {
				name = "SIGINT"
			}
			s.terminate("requested (" + name + ")")
		}
	}()
	identity := "identity not published (--no-identity)"
	if !s.cfg.noIdentity {
		identity = "identity " + s.doc.Identity
	}
	logf("Service: gateway on http://%s, the service gets %s=%d; waiting for %s (up to %ds); %s",
		s.listen, s.svc.Port.Env, s.port, s.readyCheck(), s.svc.StartTimeout(), identity)
	go s.watchReady()
}

func wantStatus(r spec.ReadyCheck) int {
	if r.Status == 0 {
		return http.StatusOK
	}
	return r.Status
}

func (s *serveSession) watchReady() {
	deadline := s.started.Add(time.Duration(s.svc.StartTimeout()) * time.Second)
	client := &http.Client{Timeout: 5 * time.Second}
	for {
		select {
		case <-s.exited:
			return
		case <-time.After(500 * time.Millisecond):
		}
		if s.stopping.Load() {
			return
		}
		if s.isReady(client) {
			s.mu.Lock()
			s.readyAfter = time.Since(s.started)
			s.doc.Ready = true
			s.doc.Instance.ReadyAt = time.Now().UTC().Format(time.RFC3339)
			s.mu.Unlock()
			s.register() // before ready: a client that sees "ready" must also find the registration
			s.ready.Store(true)
			logf("Service ready after %.1fs: http://%s (stop with Ctrl-C)", s.readyAfter.Seconds(), s.listen)
			return
		}
		if time.Now().After(deadline) {
			s.terminate(fmt.Sprintf("not ready within %ds", s.svc.StartTimeout()))
			return
		}
	}
}

func (s *serveSession) isReady(client *http.Client) bool {
	r := s.svc.Ready
	addr := "127.0.0.1:" + strconv.Itoa(s.port)
	switch {
	case r.HTTP != "":
		resp, err := client.Get("http://" + addr + r.HTTP)
		if err != nil {
			return false
		}
		_, _ = io.Copy(io.Discard, resp.Body)
		resp.Body.Close()
		return resp.StatusCode == wantStatus(r)
	case r.TCP:
		c, err := net.DialTimeout("tcp", addr, time.Second)
		if err == nil {
			c.Close()
		}
		return err == nil
	default:
		return s.logReady.Load()
	}
}

func (s *serveSession) serveHTTP(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path == service.WellKnownPath && !s.cfg.noIdentity {
		s.mu.Lock()
		data, _ := json.MarshalIndent(s.doc, "", "  ")
		s.mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		if !s.ready.Load() || s.stopping.Load() {
			w.Header().Set("Retry-After", "2")
			w.WriteHeader(http.StatusServiceUnavailable)
		}
		_, _ = w.Write(data)
		return
	}
	if s.stopping.Load() {
		http.Error(w, `{"error": {"message": "reproflow gateway: the service is stopping", "type": "reproflow_service_stopping"}}`, http.StatusServiceUnavailable)
		return
	}
	if !s.ready.Load() {
		w.Header().Set("Retry-After", "2")
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusServiceUnavailable)
		_, _ = w.Write([]byte(`{"error": {"message": "reproflow gateway: the service is starting", "type": "reproflow_service_starting"}}`))
		return
	}
	s.requests.Add(1)
	s.proxy.ServeHTTP(w, r)
}

// terminate stops the service once: SIGTERM to its process group, a kill after the grace period.
func (s *serveSession) terminate(reason string) {
	if !s.stopping.CompareAndSwap(false, true) {
		return
	}
	s.mu.Lock()
	s.stopReason = reason
	proc := s.proc
	s.mu.Unlock()
	logf("Service: stopping (%s)", reason)
	if proc == nil {
		return
	}
	_ = syscall.Kill(-proc.Pid, syscall.SIGTERM)
	go func() {
		select {
		case <-s.exited:
		case <-time.After(stopGrace):
			logf("Service: still running after %s, killing it", stopGrace)
			_ = syscall.Kill(-proc.Pid, syscall.SIGKILL)
		}
	}()
}

// hooks connect the node's process: its own process group, output for log readiness.
func (s *serveSession) hooks() nix.RunHooks {
	h := nix.RunHooks{ProcessGroup: true, OnStart: func(p *os.Process) {
		s.mu.Lock()
		s.proc = p
		s.mu.Unlock()
		if s.stopping.Load() { // a signal came before the process started
			_ = syscall.Kill(-p.Pid, syscall.SIGTERM)
		}
	}}
	if s.logRegexp != nil {
		pr, pw := io.Pipe()
		go func() {
			sc := bufio.NewScanner(pr)
			sc.Buffer(make([]byte, 64<<10), 1<<20)
			for sc.Scan() {
				if !s.logReady.Load() && s.logRegexp.MatchString(sc.Text()) {
					s.logReady.Store(true)
				}
			}
			_, _ = io.Copy(io.Discard, pr)
		}()
		h.Output = pw
	}
	return h
}

// finish closes the gateway after the node exited and returns the runlog's service section.
func (s *serveSession) finish(exitCode int) *runlog.ServiceRun {
	close(s.exited)
	signal.Stop(s.signals)
	close(s.signals)
	if s.srv != nil {
		_ = s.srv.Close()
	}
	if s.regFile != "" {
		_ = os.Remove(s.regFile)
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	reason := s.stopReason
	if reason == "" {
		reason = fmt.Sprintf("exited (code %d)", exitCode)
		if !s.ready.Load() {
			reason = fmt.Sprintf("exited before it was ready (code %d)", exitCode)
		}
	}
	rec := &runlog.ServiceRun{Listen: s.listen, PortEnv: s.svc.Port.Env, Port: s.port, ReadyCheck: s.readyCheck(),
		Ready: s.ready.Load(), Requests: int(s.requests.Load()), Stop: reason, IdentityMode: "published"}
	if s.ready.Load() {
		rec.ReadyAfterS = s.readyAfter.Seconds()
	}
	if s.cfg.noIdentity {
		rec.IdentityMode = "off (--no-identity)"
	} else {
		doc := s.doc
		rec.Identity, rec.Document = doc.Identity, &doc
	}
	return rec
}

// stoppedOnRequest: a ready service stopped by the user ended as intended.
func (s *serveSession) stoppedOnRequest() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.ready.Load() && strings.HasPrefix(s.stopReason, "requested")
}

// Registration: a running service of a project, so client runs find it
// (`uses.<name>.node`). One file per project directory and node.
type serviceRegistration struct {
	URL        string `json:"url"`
	Identity   string `json:"identity,omitempty"`
	RunID      string `json:"run_id"`
	PID        int    `json:"pid"` // the serving reproflow process
	SpecDigest string `json:"spec_digest"`
}

func registrationPath(projectDir, node string) string {
	sum := sha256.Sum256([]byte(projectDir + "#" + node))
	return filepath.Join(cacheDir(), "services", hex.EncodeToString(sum[:])[:16]+".json")
}

func (s *serveSession) register() {
	dir, node, _ := strings.Cut(s.project, "#")
	path := registrationPath(dir, node)
	s.mu.Lock()
	reg := serviceRegistration{URL: "http://" + s.listen, RunID: s.doc.Instance.RunID, PID: os.Getpid(),
		SpecDigest: s.doc.What.SpecDigest}
	if !s.cfg.noIdentity {
		reg.Identity = s.doc.Identity
	}
	s.mu.Unlock()
	data, _ := json.MarshalIndent(reg, "", "  ")
	if os.MkdirAll(filepath.Dir(path), 0o755) == nil && os.WriteFile(path, data, 0o644) == nil {
		s.regFile = path
	}
}

// findRegistration returns the running service of a project's node, if any.
func findRegistration(projectDir, node string) (*serviceRegistration, bool) {
	data, err := os.ReadFile(registrationPath(projectDir, node))
	if err != nil {
		return nil, false
	}
	var reg serviceRegistration
	if json.Unmarshal(data, &reg) != nil || reg.PID <= 0 || syscall.Kill(reg.PID, 0) != nil {
		return nil, false // stale: the serving process is gone
	}
	return &reg, true
}

// identityWhat collects what runs for the identity document.
func identityWhat(ct *compiledTarget, node spec.Node, plans []*artifactPlan, options, overrides map[string]string,
	seed *runlog.SeedInfo, flakeHash, sourceIdentity, reproducibility string) service.What {
	w := service.What{
		Project: ct.Spec.Project.Name, Node: ct.Node, SpecDigest: ct.Spec.SpecDigest,
		Source:          service.Source{FlakeHash: flakeHash, SourceIdentity: sourceIdentity},
		Options:         maskedEnv(declaredOrNil(options)),
		Overrides:       maskedEnv(declaredOrNil(overrides)),
		Reproducibility: reproducibility,
		Protocol:        node.Service.Protocol, VolatileFields: node.Service.VolatileFields,
		Determinism: node.Service.Determinism,
	}
	if seed != nil {
		w.Seed = seed.Value
	}
	w.Host = map[string]string{}
	if system := nix.CurrentSystemOrEmpty(nix.ModeNix); system != "" {
		w.Host["system"] = system
	}
	for _, c := range hostRequirementRecords(node, currentEnvMap()) {
		v := c.Version
		if v == "" {
			v = c.Status
		}
		w.Host[c.Name] = v
	}
	if node.Profile != nil {
		w.Profile = &service.Profile{Name: node.Profile.Name, Level: node.Profile.Level}
	}
	for _, p := range plans {
		if p.role == "output" {
			continue
		}
		if w.Artifacts == nil {
			w.Artifacts = map[string]string{}
		}
		switch {
		case p.record != nil && p.record.Fingerprint != "":
			w.Artifacts[p.name] = p.record.Fingerprint
		case p.state != nil && p.state.Fingerprint != "":
			w.Artifacts[p.name] = p.state.Fingerprint
		case p.record != nil:
			w.Artifacts[p.name] = p.record.Status
		default:
			w.Artifacts[p.name] = p.status
		}
	}
	return w
}

func cmdServe(opts GlobalOptions, target string, extraCmdArgs, extraRunArgs []string) error {
	cfg := serveConfig{}
	var rest []string
	for i := 0; i < len(extraCmdArgs); i++ {
		switch a := extraCmdArgs[i]; a {
		case "--listen":
			if i+1 >= len(extraCmdArgs) {
				return fmt.Errorf("--listen requires HOST:PORT")
			}
			cfg.listen = extraCmdArgs[i+1]
			i++
		case "--no-identity":
			cfg.noIdentity = true
		default:
			rest = append(rest, a)
		}
	}
	if isRunLogPath(target) {
		return fmt.Errorf("serve: give a project node (reproflow serve .#NODE), not a runlog")
	}
	return cmdRunWith(opts, target, rest, extraRunArgs, &cfg)
}
