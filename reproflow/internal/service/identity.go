// Package service holds what service gateways and their clients share: the
// identity document, its digest, the HTTP names, and the comparison of
// answers that leaves out fields a service declares volatile.
package service

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"sort"
	"strings"
)

const (
	Schema = "reproflow.service-identity/1"
	// The identity document, served by the gateway.
	WellKnownPath = "/.well-known/reproflow"
	// Response headers the gateway adds: what runs, and which start of it.
	IdentityHeader = "Reproflow-Service-Identity"
	InstanceHeader = "Reproflow-Service-Instance"
)

// What describes what runs. Its digest is the service identity: the same for
// every start of the same build and configuration, so clients can pin it.
type What struct {
	Project         string            `json:"project"`
	Node            string            `json:"node"`
	SpecDigest      string            `json:"spec_digest"`
	Source          Source            `json:"source"`
	Artifacts       map[string]string `json:"artifacts,omitempty"` // name -> pinned digest
	Options         map[string]string `json:"options,omitempty"`   // declared run-time choices (masked)
	Overrides       map[string]string `json:"overrides,omitempty"` // env overrides (masked)
	Seed            *int64            `json:"seed,omitempty"`
	Profile         *Profile          `json:"profile,omitempty"`
	Reproducibility string            `json:"reproducibility"`
	Protocol        string            `json:"protocol,omitempty"`
	VolatileFields  []string          `json:"volatile_fields,omitempty"`
	Determinism     string            `json:"determinism"`
	// The host facts the node depends on: platform, and each host requirement
	// it declares with the version found (e.g. a GPU driver). Answers can
	// differ across them, so they are part of what runs.
	Host map[string]string `json:"host,omitempty"`
}

type Source struct {
	FlakeHash      string `json:"flake_hash,omitempty"`
	SourceIdentity string `json:"source_identity,omitempty"`
}

type Profile struct {
	Name  string `json:"name"`
	Level string `json:"level,omitempty"`
}

// Instance describes one start of the service.
type Instance struct {
	RunID            string `json:"run_id"`
	StartedAt        string `json:"started_at"`
	ReadyAt          string `json:"ready_at,omitempty"`
	ReproflowVersion string `json:"reproflow_version"`
}

// Document is what GET /.well-known/reproflow returns.
type Document struct {
	Schema   string   `json:"schema"`
	Ready    bool     `json:"ready"`
	Identity string   `json:"identity"`
	What     What     `json:"what"`
	Instance Instance `json:"instance"`
	// Signatures, hardware attestation reports, transparency log entries
	// (docs/service_nodes.md, "Verification chain"). Empty for now.
	Attestations []json.RawMessage `json:"attestations"`
}

// Digest is the identity of what: sha256 over its canonical JSON.
func Digest(w What) string {
	data, _ := json.Marshal(w) // struct fields in order, maps sorted
	sum := sha256.Sum256(data)
	return "sha256:" + hex.EncodeToString(sum[:])
}

// NewDocument fills the identity digest.
func NewDocument(w What, inst Instance) Document {
	if w.Determinism == "" {
		w.Determinism = "unknown"
	}
	return Document{Schema: Schema, Identity: Digest(w), What: w, Instance: inst, Attestations: []json.RawMessage{}}
}

// Normalize returns a response body for comparison: JSON (and each "data:"
// line of an event stream) with the volatile fields removed at any depth and
// keys sorted; anything else as it is.
func Normalize(body []byte, volatile []string) []byte {
	drop := map[string]bool{}
	for _, f := range volatile {
		drop[f] = true
	}
	if out, ok := normalizeJSON(body, drop); ok {
		return out
	}
	if !bytes.Contains(body, []byte("data:")) {
		return body
	}
	var b bytes.Buffer
	for _, line := range strings.Split(string(body), "\n") {
		if rest, ok := strings.CutPrefix(line, "data:"); ok {
			if out, ok := normalizeJSON([]byte(strings.TrimSpace(rest)), drop); ok {
				b.WriteString("data: ")
				b.Write(out)
				b.WriteByte('\n')
				continue
			}
		}
		b.WriteString(line)
		b.WriteByte('\n')
	}
	return b.Bytes()
}

func normalizeJSON(body []byte, drop map[string]bool) ([]byte, bool) {
	body = bytes.TrimSpace(body)
	if len(body) == 0 || (body[0] != '{' && body[0] != '[') {
		return nil, false
	}
	dec := json.NewDecoder(bytes.NewReader(body))
	dec.UseNumber()
	var v any
	if dec.Decode(&v) != nil {
		return nil, false
	}
	out, err := json.Marshal(strip(v, drop))
	return out, err == nil
}

func strip(v any, drop map[string]bool) any {
	switch t := v.(type) {
	case map[string]any:
		keys := make([]string, 0, len(t))
		for k := range t {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		out := map[string]any{}
		for _, k := range keys {
			if !drop[k] {
				out[k] = strip(t[k], drop)
			}
		}
		return out
	case []any:
		for i := range t {
			t[i] = strip(t[i], drop)
		}
	}
	return v
}
