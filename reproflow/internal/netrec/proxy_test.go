package netrec

import (
	"crypto/tls"
	"crypto/x509"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync/atomic"
	"testing"
)

// An upstream "LLM API": every answer is new (a counter), like sampling.
func fakeAPI(t *testing.T) (*httptest.Server, *int64) {
	var calls int64
	srv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := atomic.AddInt64(&calls, 1)
		body, _ := io.ReadAll(r.Body)
		switch r.URL.Path {
		case "/v1/chat/completions":
			w.Header().Set("Content-Type", "application/json")
			fmt.Fprintf(w, `{"model": "fake-model-2026-01-01", "system_fingerprint": "fp_1", "answer": %d, "asked": %q}`, n, body)
		case "/v1/stream":
			w.Header().Set("Content-Type", "text/event-stream")
			for i := 0; i < 3; i++ {
				fmt.Fprintf(w, "data: {\"model\": \"fake-model-2026-01-01\", \"chunk\": %d, \"call\": %d}\n\n", i, n)
				w.(http.Flusher).Flush()
			}
		default:
			http.NotFound(w, r)
		}
	}))
	return srv, &calls
}

func clientVia(t *testing.T, proxyURL string, caPEM []byte) *http.Client {
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(caPEM) {
		t.Fatal("bad CA")
	}
	pu, _ := url.Parse(proxyURL)
	return &http.Client{Transport: &http.Transport{Proxy: http.ProxyURL(pu), TLSClientConfig: &tls.Config{RootCAs: pool}}}
}

func call(t *testing.T, c *http.Client, method, u, body, apiKey string) (int, string) {
	req, _ := http.NewRequest(method, u, strings.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+apiKey) // must not matter
	resp, err := c.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(data)
}

func TestRecordReplay(t *testing.T) {
	api, calls := fakeAPI(t)
	dir := t.TempDir()

	// record
	p, err := New(Record, nil, NewRecording(dir))
	if err != nil {
		t.Fatal(err)
	}
	p.Upstream.TLSClientConfig = &tls.Config{RootCAs: api.Client().Transport.(*http.Transport).TLSClientConfig.RootCAs}
	addr, _ := p.Start()
	c := clientVia(t, addr, p.CAPEM)
	chat := api.URL + "/v1/chat/completions"
	var recorded []string
	for _, body := range []string{`{"q": "hi", "temperature": 1}`, `{"temperature": 1, "q": "hi"}`, `{"q": "other"}`} {
		_, out := call(t, c, "POST", chat, body, "key-A")
		recorded = append(recorded, out)
	}
	_, stream := call(t, c, "GET", api.URL+"/v1/stream", "", "key-A")
	recorded = append(recorded, stream)
	sum, err := p.Stop()
	if err != nil || sum.Recorded != 4 || len(sum.Models) != 1 || sum.Models[0] != "fake-model-2026-01-01" {
		t.Fatalf("summary %+v, %v", sum, err)
	}
	fp, err := p.Out.Save()
	if err != nil || !strings.HasPrefix(fp, "sha256:") {
		t.Fatal(fp, err)
	}
	if strings.Contains(fmt.Sprint(p.Out.Entries), "key-A") {
		t.Fatal("credentials in the recording")
	}

	// replay: the API is gone, the answers are the same (also the second, "sampled" one)
	api.Close()
	before := atomic.LoadInt64(calls)
	src, err := Load(dir)
	if err != nil {
		t.Fatal(err)
	}
	p2, _ := New(Replay, src, nil)
	addr2, _ := p2.Start()
	c2 := clientVia(t, addr2, p2.CAPEM)
	var replayed []string
	for _, body := range []string{`{"q":"hi","temperature":1}`, `{"q": "hi", "temperature": 1}`, `{"q": "other"}`} {
		_, out := call(t, c2, "POST", chat, body, "another-key")
		replayed = append(replayed, out)
	}
	_, out := call(t, c2, "GET", api.URL+"/v1/stream", "", "")
	replayed = append(replayed, out)
	for i := range recorded {
		if recorded[i] != replayed[i] {
			t.Errorf("response %d: recorded %q, replayed %q", i, recorded[i], replayed[i])
		}
	}
	status, _ := call(t, c2, "POST", chat, `{"q": "never asked"}`, "")
	sum2, _ := p2.Stop()
	if status != http.StatusFailedDependency || len(sum2.Misses) != 1 || sum2.Replayed != 4 || atomic.LoadInt64(calls) != before {
		t.Fatalf("status %d, summary %+v", status, sum2)
	}
}
