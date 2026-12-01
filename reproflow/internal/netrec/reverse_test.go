package netrec

import (
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync/atomic"
	"testing"
)

// Reverse mode: keyed by service name, so a recording made against one
// endpoint replays without any endpoint; endpoint paths are kept.
func TestReverseRecordReplay(t *testing.T) {
	var calls int64
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := atomic.AddInt64(&calls, 1)
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Reproflow-Service-Identity", "sha256:abc")
		w.Header().Set("Reproflow-Service-Instance", "run-1")
		fmt.Fprintf(w, `{"path": %q, "n": %d}`, r.URL.Path, n)
	}))
	defer up.Close()
	endpoint, _ := url.Parse(up.URL + "/prefix")

	dir := t.TempDir()
	out := NewRecording(dir)
	p, err := New(Record, nil, out)
	if err != nil {
		t.Fatal(err)
	}
	base, err := p.StartReverse("llm", endpoint)
	if err != nil {
		t.Fatal(err)
	}
	post := func(base string) (int, string) {
		resp, err := http.Post(base+"/v1/chat", "application/json", strings.NewReader(`{"q": 1}`))
		if err != nil {
			t.Fatal(err)
		}
		defer resp.Body.Close()
		b, _ := io.ReadAll(resp.Body)
		return resp.StatusCode, string(b)
	}
	_, first := post(base)
	if !strings.Contains(first, `"/prefix/v1/chat"`) {
		t.Fatalf("endpoint path not kept: %s", first)
	}
	if _, err := p.Stop(); err != nil {
		t.Fatal(err)
	}
	if _, err := out.Save(); err != nil {
		t.Fatal(err)
	}
	e := out.Entries[0]
	if e.URL != "service://llm/v1/chat" || e.ServiceIdentity != "sha256:abc" || e.ServiceInstance != "run-1" {
		t.Fatalf("entry: %+v", e)
	}

	src, err := Load(dir)
	if err != nil {
		t.Fatal(err)
	}
	r, _ := New(Replay, src, nil)
	base2, err := r.StartReverse("llm", nil) // no endpoint at all
	if err != nil {
		t.Fatal(err)
	}
	defer r.Stop()
	status, replayed := post(base2)
	if status != 200 || replayed != first || atomic.LoadInt64(&calls) != 1 {
		t.Fatalf("replay: %d %s (calls %d)", status, replayed, calls)
	}
	if status, _ := post(base2); status != http.StatusFailedDependency {
		t.Fatalf("asked again: want a miss, got %d", status)
	}
}
