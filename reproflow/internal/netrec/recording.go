// Package netrec records and replays a node's HTTP(S) traffic.
//
// A run's recording is a directory: index.jsonl (one entry per request, in
// arrival order) and blobs/<sha256> (request and response bodies). Requests are
// matched by a key over what identifies them (method, URL, canonical body, a
// few content-negotiation headers), never by credentials, cookies or request
// ids; identical requests are told apart by their sequence number.
package netrec

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

// Entry is one recorded request and its response.
type Entry struct {
	Key         string            `json:"key"`
	Seq         int               `json:"seq"` // n-th request with this key in the run
	Method      string            `json:"method"`
	URL         string            `json:"url"`
	RequestBody string            `json:"request_body,omitempty"` // sha256 of the blob
	Status      int               `json:"status"`
	Header      map[string]string `json:"header,omitempty"` // response headers worth replaying
	Body        string            `json:"body"`             // sha256 of the blob
	Bytes       int               `json:"bytes"`
	Model       string            `json:"model,omitempty"`              // LLM APIs: the model that answered
	Fingerprint string            `json:"system_fingerprint,omitempty"` // OpenAI's backend configuration
	// Reverse mode: the identity and instance of the service that answered
	// (from its gateway's headers).
	ServiceIdentity string `json:"service_identity,omitempty"`
	ServiceInstance string `json:"service_instance,omitempty"`
}

// Recording is a run's requests and responses.
type Recording struct {
	Dir     string
	Entries []Entry
	byKey   map[string][]int // key -> entry indexes, in seq order
}

func NewRecording(dir string) *Recording {
	return &Recording{Dir: dir, byKey: map[string][]int{}}
}

// Load reads a recording directory.
func Load(dir string) (*Recording, error) {
	f, err := os.Open(filepath.Join(dir, "index.jsonl"))
	if err != nil {
		return nil, err
	}
	defer f.Close()
	rec := NewRecording(dir)
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 1<<20), 1<<26)
	for sc.Scan() {
		var e Entry
		if err := json.Unmarshal(sc.Bytes(), &e); err != nil {
			return nil, fmt.Errorf("%s: %w", dir, err)
		}
		rec.add(e)
	}
	return rec, sc.Err()
}

func (r *Recording) add(e Entry) {
	r.byKey[e.Key] = append(r.byKey[e.Key], len(r.Entries))
	r.Entries = append(r.Entries, e)
}

// Lookup returns the seq-th recorded response to key.
func (r *Recording) Lookup(key string, seq int) (Entry, bool) {
	idx := r.byKey[key]
	if seq >= len(idx) {
		return Entry{}, false
	}
	return r.Entries[idx[seq]], true
}

// Times reports how often the recording answered key.
func (r *Recording) Times(key string) int { return len(r.byKey[key]) }

// Recorded reports how many requests to method+url the recording holds (for
// telling a changed request apart from an unrecorded one).
func (r *Recording) Recorded(method, rawURL string) int {
	n := 0
	for _, e := range r.Entries {
		if e.Method == method && e.URL == rawURL {
			n++
		}
	}
	return n
}

// CopyFrom adds src's entries and blobs (record-missing grows a copy).
func (r *Recording) CopyFrom(src *Recording) error {
	for _, e := range src.Entries {
		for _, sum := range []string{e.Body, e.RequestBody} {
			if sum == "" {
				continue
			}
			data, err := src.Blob(sum)
			if err != nil {
				return err
			}
			if _, err := r.putBlob(data); err != nil {
				return err
			}
		}
		r.add(e)
	}
	return nil
}

func (r *Recording) Blob(sum string) ([]byte, error) {
	return os.ReadFile(filepath.Join(r.Dir, "blobs", sum))
}

func (r *Recording) putBlob(data []byte) (string, error) {
	h := sha256.Sum256(data)
	sum := hex.EncodeToString(h[:])
	path := filepath.Join(r.Dir, "blobs", sum)
	if _, err := os.Stat(path); err == nil {
		return sum, nil
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return "", err
	}
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, data, 0o444); err != nil {
		return "", err
	}
	return sum, os.Rename(tmp, path)
}

// Save writes the index; its sha256 is the recording's fingerprint.
func (r *Recording) Save() (string, error) {
	var buf bytes.Buffer
	for _, e := range r.Entries {
		line, err := json.Marshal(e)
		if err != nil {
			return "", err
		}
		buf.Write(line)
		buf.WriteByte('\n')
	}
	if err := os.MkdirAll(r.Dir, 0o755); err != nil {
		return "", err
	}
	if err := os.WriteFile(filepath.Join(r.Dir, "index.jsonl"), buf.Bytes(), 0o644); err != nil {
		return "", err
	}
	sum := sha256.Sum256(buf.Bytes())
	return "sha256:" + hex.EncodeToString(sum[:]), nil
}

// Headers that select the response's form; everything else (credentials,
// cookies, user agents, request and trace ids, SDK telemetry) is left out.
var keyHeaders = []string{"Accept", "Anthropic-Beta", "Anthropic-Version", "Content-Type", "Openai-Beta"}

// Response headers a replay returns (the body is stored decoded).
var replayHeaders = []string{"Content-Type", "Reproflow-Service-Identity", "Reproflow-Service-Instance", "Openai-Model", "Openai-Organization", "Openai-Version", "Anthropic-Organization-Id"}

// RequestKey identifies a request by what it asks for.
func RequestKey(method string, u *url.URL, h http.Header, body []byte) string {
	q := u.Query() // Encode sorts by key
	canon := strings.ToLower(u.Scheme) + "://" + strings.ToLower(u.Host) + u.EscapedPath()
	if len(q) > 0 {
		canon += "?" + q.Encode()
	}
	var b strings.Builder
	fmt.Fprintf(&b, "%s %s\n", method, canon)
	for _, k := range keyHeaders {
		if v := h.Values(k); len(v) > 0 {
			fmt.Fprintf(&b, "%s: %s\n", k, strings.Join(v, ", "))
		}
	}
	b.WriteString("\n")
	b.Write(canonicalBody(body))
	sum := sha256.Sum256([]byte(b.String()))
	return hex.EncodeToString(sum[:])
}

// canonicalBody: JSON with sorted keys and no insignificant whitespace (SDKs
// differ in key order), anything else as it is.
func canonicalBody(body []byte) []byte {
	if len(body) == 0 || !json.Valid(body) {
		return body
	}
	dec := json.NewDecoder(bytes.NewReader(body))
	dec.UseNumber()
	var v any
	if dec.Decode(&v) != nil {
		return body
	}
	out, err := json.Marshal(v) // maps marshal with sorted keys
	if err != nil {
		return body
	}
	return out
}

var (
	modelField       = regexp.MustCompile(`"model"\s*:\s*"([^"]+)"`)
	fingerprintField = regexp.MustCompile(`"system_fingerprint"\s*:\s*"([^"]+)"`)
)

// modelOf finds the answering model in a JSON or event-stream response.
func modelOf(contentType string, body []byte) (model, fingerprint string) {
	if !strings.Contains(contentType, "json") && !strings.Contains(contentType, "event-stream") {
		return "", ""
	}
	if m := modelField.FindSubmatch(body); m != nil {
		model = string(m[1])
	}
	if m := fingerprintField.FindSubmatch(body); m != nil {
		fingerprint = string(m[1])
	}
	return model, fingerprint
}

// Summary describes a run's traffic for the runlog.
type Summary struct {
	Requests int      `json:"requests"`
	Recorded int      `json:"recorded,omitempty"`
	Replayed int      `json:"replayed,omitempty"`
	Misses   []string `json:"misses,omitempty"` // replay: requests without a recorded response
	Hosts    []string `json:"hosts,omitempty"`
	Models   []string `json:"models,omitempty"`
}

func sortedKeys(m map[string]bool) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}
