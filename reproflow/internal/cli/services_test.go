package cli

import (
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"reproflow/internal/runlog"
	"reproflow/internal/service"
	"reproflow/internal/spec"
)

// fakeBackend plays the service process on the port the core chose. Answers
// carry a fresh "id" (volatile) and a content that changes when *variant does.
func fakeBackend(t *testing.T, port int, variant *int64) *http.Server {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:"+strconv.Itoa(port))
	if err != nil {
		t.Fatal(err)
	}
	var n int64
	srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/health":
			w.WriteHeader(200)
		default:
			id := atomic.AddInt64(&n, 1)
			body, _ := io.ReadAll(r.Body)
			w.Header().Set("Content-Type", "application/json")
			fmt.Fprintf(w, `{"id": "req-%d", "path": %q, "asked": %q, "variant": %d}`, id, r.URL.Path, body, atomic.LoadInt64(variant))
		}
	})}
	go func() { _ = srv.Serve(ln) }()
	t.Cleanup(func() { _ = srv.Close() })
	return srv
}

func serviceNode(ready spec.ReadyCheck, timeout int) spec.Node {
	return spec.Node{Run: "x", Service: &spec.Service{Port: spec.ServicePort{Env: "RF_SERVICE_PORT"}, Ready: ready,
		StartTimeoutS: timeout, Protocol: "test-json", VolatileFields: []string{"id"}}}
}

func waitFor(t *testing.T, what string, cond func() bool) {
	t.Helper()
	for i := 0; i < 100; i++ {
		if cond() {
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	t.Fatalf("timed out waiting for %s", what)
}

func get(t *testing.T, u string) (*http.Response, string) {
	t.Helper()
	resp, err := http.Get(u)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(resp.Body)
	return resp, string(b)
}

func post(t *testing.T, u, body string) (int, string) {
	t.Helper()
	resp, err := http.Post(u, "application/json", strings.NewReader(body))
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(b)
}

func startServed(t *testing.T, project string, variant *int64) (*serveSession, spec.Node) {
	t.Helper()
	node := serviceNode(spec.ReadyCheck{HTTP: "/health"}, 10)
	s, err := newServeSession(serveConfig{}, project, "llm", node)
	if err != nil {
		t.Fatal(err)
	}
	s.start(service.What{Project: "demo", Node: "llm", SpecDigest: "sha256:spec1", Protocol: "test-json",
		VolatileFields: []string{"id"}}, "run-1")
	fakeBackend(t, s.port, variant)
	waitFor(t, "ready", s.ready.Load)
	return s, node
}

func TestServeGatewayLifecycle(t *testing.T) {
	t.Setenv("XDG_CACHE_HOME", t.TempDir())
	project := t.TempDir()
	node := serviceNode(spec.ReadyCheck{HTTP: "/health"}, 10)
	s, err := newServeSession(serveConfig{}, project, "llm", node)
	if err != nil {
		t.Fatal(err)
	}
	if s.env()["RF_SERVICE_PORT"] != strconv.Itoa(s.port) {
		t.Fatalf("env: %v", s.env())
	}
	s.start(service.What{Project: "demo", Node: "llm"}, "run-1")
	gw := "http://" + s.listen

	// Not ready yet: 503 everywhere, the identity says so.
	if resp, _ := get(t, gw+"/v1/x"); resp.StatusCode != 503 || resp.Header.Get("Retry-After") == "" {
		t.Fatalf("before ready: %d", resp.StatusCode)
	}
	if resp, body := get(t, gw+service.WellKnownPath); resp.StatusCode != 503 || !strings.Contains(body, `"ready": false`) {
		t.Fatalf("identity before ready: %d %s", resp.StatusCode, body)
	}
	var variant int64
	fakeBackend(t, s.port, &variant)
	waitFor(t, "ready", s.ready.Load)

	resp, body := get(t, gw+"/v1/x")
	if resp.StatusCode != 200 || resp.Header.Get(service.IdentityHeader) != s.doc.Identity ||
		resp.Header.Get(service.InstanceHeader) != "run-1" || !strings.Contains(body, `"/v1/x"`) {
		t.Fatalf("forwarded: %d %v %s", resp.StatusCode, resp.Header, body)
	}
	if resp, body := get(t, gw+service.WellKnownPath); resp.StatusCode != 200 || !strings.Contains(body, `"ready": true`) {
		t.Fatalf("identity: %d %s", resp.StatusCode, body)
	}
	reg, ok := findRegistration(project, "llm")
	if !ok || reg.URL != gw || reg.Identity != s.doc.Identity {
		t.Fatalf("registration: %+v %v", reg, ok)
	}

	s.terminate("requested (SIGINT)") // no process in this test
	if resp, _ := get(t, gw+"/v1/x"); resp.StatusCode != 503 {
		t.Fatalf("stopping: %d", resp.StatusCode)
	}
	rec := s.finish(0)
	if !rec.Ready || rec.Stop != "requested (SIGINT)" || rec.Requests != 1 || rec.Identity == "" || rec.Document == nil ||
		rec.IdentityMode != "published" || !s.stoppedOnRequest() {
		t.Fatalf("record: %+v", rec)
	}
	if _, ok := findRegistration(project, "llm"); ok {
		t.Fatal("registration left behind")
	}
}

func TestServeNotReadyInTime(t *testing.T) {
	t.Setenv("XDG_CACHE_HOME", t.TempDir())
	s, err := newServeSession(serveConfig{}, t.TempDir(), "llm", serviceNode(spec.ReadyCheck{TCP: true}, 1))
	if err != nil {
		t.Fatal(err)
	}
	s.start(service.What{}, "run-1")
	waitFor(t, "timeout", s.stopping.Load)
	rec := s.finish(1)
	if rec.Ready || rec.Stop != "not ready within 1s" || s.stoppedOnRequest() {
		t.Fatalf("record: %+v", rec)
	}
}

func TestServeLogReadinessAndNoIdentity(t *testing.T) {
	t.Setenv("XDG_CACHE_HOME", t.TempDir())
	s, err := newServeSession(serveConfig{noIdentity: true}, t.TempDir(), "llm", serviceNode(spec.ReadyCheck{Log: `listening on \d+`}, 10))
	if err != nil {
		t.Fatal(err)
	}
	s.start(service.What{}, "run-1")
	var variant int64
	fakeBackend(t, s.port, &variant)
	out := s.hooks().Output
	fmt.Fprintf(out, "loading model\n")
	time.Sleep(700 * time.Millisecond)
	if s.ready.Load() {
		t.Fatal("ready before the log line")
	}
	fmt.Fprintf(out, "server listening on 8080\n")
	waitFor(t, "ready", s.ready.Load)
	resp, _ := get(t, "http://"+s.listen+service.WellKnownPath)
	if resp.Header.Get(service.IdentityHeader) != "" || resp.StatusCode != 200 { // forwarded to the service itself
		t.Fatalf("--no-identity: %d %v", resp.StatusCode, resp.Header)
	}
	if rec := s.finish(0); rec.IdentityMode != "off (--no-identity)" || rec.Document != nil {
		t.Fatalf("record: %+v", rec)
	}
}

func clientTarget(project string, use spec.ServiceUse) (*compiledTarget, spec.Node) {
	node := spec.Node{Run: "answer", Uses: map[string]spec.ServiceUse{"llm": use}}
	s := &spec.Spec{Project: spec.Project{Name: "demo"}, SpecDigest: "sha256:spec1",
		Nodes: map[string]spec.Node{"answer": node, "llm": serviceNode(spec.ReadyCheck{TCP: true}, 5)}}
	return &compiledTarget{Dir: project, Spec: s, Node: "answer"}, node
}

func TestUsesRecordThenReplay(t *testing.T) {
	t.Setenv("XDG_CACHE_HOME", t.TempDir())
	project := t.TempDir()
	var variant int64
	served, _ := startServed(t, project, &variant)
	ct, node := clientTarget(project, spec.ServiceUse{Env: "LLM_URL", Node: "llm", Path: "/v1"})

	runlogOut := filepath.Join(t.TempDir(), "a.runlog.json")
	su, env, warnings, err := startServiceUses(ct, node, serviceFlags{}, nil, "", runlogOut)
	if err != nil || len(warnings) > 0 {
		t.Fatal(err, warnings)
	}
	if !strings.HasSuffix(env["LLM_URL"], "/v1") || strings.Contains(env["LLM_URL"], served.listen) {
		t.Fatalf("the node must get the recorder, not the gateway: %v", env)
	}
	status, first := post(t, env["LLM_URL"]+"/chat", `{"q": "hi"}`)
	if status != 200 || !strings.Contains(first, `"/v1/chat"`) {
		t.Fatalf("live: %d %s", status, first)
	}
	recs, warnings := su.stop()
	r := recs["llm"]
	if len(warnings) > 0 || r.IdentityCheck != "checked" || r.Identity != served.doc.Identity ||
		!strings.HasPrefix(r.EndpointSource, "reproflow serve .#llm") || r.Traffic == nil || r.Traffic.Recording == "" ||
		len(r.IdentitiesSeen) != 1 || r.IdentitiesSeen[0] != served.doc.Identity || r.InstancesSeen[0] != "run-1" {
		t.Fatalf("record: %+v %+v %v", r, r.Traffic, warnings)
	}

	// Resend to the live service: the same (the id field is volatile), then a changed service.
	res, err := resendService("llm", r, "", nil, http.Header{}, false)
	if err != nil || res.Same != 1 || res.CurrentIdentity != r.Identity {
		t.Fatalf("resend: %+v %v", res, err)
	}
	atomic.StoreInt64(&variant, 1)
	if res, _ := resendService("llm", r, "", nil, http.Header{}, false); len(res.Different) != 1 {
		t.Fatalf("resend after a change: %+v", res)
	}

	// Replay without the service.
	served.terminate("requested (SIGINT)")
	served.finish(0)
	su2, env2, _, err := startServiceUses(ct, node, serviceFlags{}, map[string]*runlog.ServiceUse{"llm": r}, "",
		filepath.Join(t.TempDir(), "b.runlog.json"))
	if err != nil {
		t.Fatal(err)
	}
	if status, replayed := post(t, env2["LLM_URL"]+"/chat", `{"q": "hi"}`); status != 200 || replayed != first {
		t.Fatalf("replay: %d %s", status, replayed)
	}
	recs2, _ := su2.stop()
	if r2 := recs2["llm"]; r2.EndpointSource != "recording (replay)" || r2.Traffic.Replayed != 1 || r2.Identity != r.Identity {
		t.Fatalf("replay record: %+v %+v", r2, r2.Traffic)
	}
}

func TestUsesPinAndOptOuts(t *testing.T) {
	t.Setenv("XDG_CACHE_HOME", t.TempDir())
	project := t.TempDir()
	var variant int64
	served, _ := startServed(t, project, &variant)
	defer served.finish(0)
	gw := "http://" + served.listen
	out := filepath.Join(t.TempDir(), "c.runlog.json")

	ct, node := clientTarget(project, spec.ServiceUse{Env: "LLM_URL", Endpoint: gw, Identity: "sha256:pinned"})
	if _, _, _, err := startServiceUses(ct, node, serviceFlags{}, nil, "", out); err == nil || !strings.Contains(err.Error(), "pins sha256:pinned") {
		t.Fatalf("pin mismatch: %v", err)
	}
	su, _, warnings, err := startServiceUses(ct, node, serviceFlags{allowIdentityChange: true}, nil, "", out)
	if err != nil || len(warnings) != 1 {
		t.Fatal(err, warnings)
	}
	recs, _ := su.stop()
	if recs["llm"].PinStatus != "mismatch (allowed)" || recs["llm"].EndpointSource != "spec" {
		t.Fatalf("allowed: %+v", recs["llm"])
	}
	ct, node = clientTarget(project, spec.ServiceUse{Env: "LLM_URL", Endpoint: gw, Identity: served.doc.Identity})
	su, _, _, err = startServiceUses(ct, node, serviceFlags{}, nil, "", out)
	if err != nil {
		t.Fatal(err)
	}
	if recs, _ = su.stop(); recs["llm"].PinStatus != "match" {
		t.Fatalf("pin: %+v", recs["llm"])
	}

	// An endpoint without a reproflow identity: refused, unless opted out.
	plain := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { http.NotFound(w, r) }))
	defer plain.Close()
	ct, node = clientTarget(project, spec.ServiceUse{Env: "LLM_URL"})
	flags := serviceFlags{endpoints: map[string]string{"llm": plain.URL}}
	if _, _, _, err := startServiceUses(ct, node, flags, nil, "", out); err == nil || !strings.Contains(err.Error(), "publishes no reproflow identity") {
		t.Fatalf("no identity: %v", err)
	}
	flags.noIdentity, flags.noRecord = true, true
	su, env, warnings, err := startServiceUses(ct, node, flags, nil, "", out)
	if err != nil {
		t.Fatal(err)
	}
	recs, _ = su.stop()
	r := recs["llm"]
	if env["LLM_URL"] != plain.URL || r.IdentityCheck != "off (--no-service-identity)" || r.RecordingOff != "--no-service-record" ||
		r.Traffic != nil || len(warnings) != 1 || r.EndpointSource != "--service" {
		t.Fatalf("opt-outs: %v %+v %v", env, r, warnings)
	}

	// Not served, no endpoint: say how to start it.
	ct, node = clientTarget(t.TempDir(), spec.ServiceUse{Env: "LLM_URL", Node: "llm"})
	if _, _, _, err := startServiceUses(ct, node, serviceFlags{}, nil, "", out); err == nil || !strings.Contains(err.Error(), "reproflow serve .#llm") {
		t.Fatalf("not served: %v", err)
	}
	if _, _, _, err := startServiceUses(ct, node, serviceFlags{endpoints: map[string]string{"other": gw}}, nil, "", out); err == nil ||
		!strings.Contains(err.Error(), "uses no service") {
		t.Fatalf("unknown --service: %v", err)
	}
}
