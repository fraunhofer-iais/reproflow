package spec

// Service nodes and the services a node uses (see docs/service_nodes.md).
//
// A service node listens on a port the core chooses and passes through
// Service.Port.Env; `reproflow serve` runs it behind a gateway that publishes
// its identity. A client node names the services it uses; `reproflow run`
// connects it to an endpoint (it never starts services itself), records the
// traffic and the identity of what answered.
//
// The core knows no protocol: Protocol is an opaque label, VolatileFields and
// Determinism are what the plugin (or a profile) states about the service.

import (
	"encoding/json"
	"fmt"
	"net/url"
	"regexp"
	"sort"
	"strings"
)

type Service struct {
	Port ServicePort `json:"port"`
	// When the service is ready: exactly one of HTTP (a path answering
	// Status, default 200), TCP (the port accepts connections) or Log (a
	// regular expression matching a line of the service's output).
	Ready         ReadyCheck `json:"ready"`
	StartTimeoutS int        `json:"start_timeout_s,omitempty"`
	Protocol      string     `json:"protocol,omitempty"`
	// JSON fields of responses that differ between identical requests by
	// design (ids, timestamps, timings); left out when answers are compared.
	VolatileFields []string `json:"volatile_fields,omitempty"`
	// What the service claims about identical requests, e.g. "deterministic
	// (one slot, no prompt cache)"; "" means unknown.
	Determinism string `json:"determinism,omitempty"`
}

type ServicePort struct {
	Env string `json:"env"`
}

type ReadyCheck struct {
	HTTP   string `json:"http,omitempty"`
	Status int    `json:"status,omitempty"`
	TCP    bool   `json:"tcp,omitempty"`
	Log    string `json:"log,omitempty"`
}

// DefaultStartTimeoutS applies when a service declares none.
const DefaultStartTimeoutS = 600

func (s Service) StartTimeout() int {
	if s.StartTimeoutS > 0 {
		return s.StartTimeoutS
	}
	return DefaultStartTimeoutS
}

// IdentityOff as ServiceUse.Identity: don't fetch or check the identity.
const IdentityOff = "off"

// ServiceUse is one service a client node uses.
type ServiceUse struct {
	// The variable that gets the service's base URL.
	Env string `json:"env"`
	// A service node of this project: found while `reproflow serve` runs it.
	Node string `json:"node,omitempty"`
	// A fixed endpoint (base URL), e.g. another provider's service.
	Endpoint string `json:"endpoint,omitempty"`
	// Path appended to the endpoint for the client (e.g. "/v1").
	Path string `json:"path,omitempty"`
	// A pinned identity ("sha256:..."), or "off".
	Identity string `json:"identity,omitempty"`
	// Record the traffic (default true).
	Record *bool `json:"record,omitempty"`
}

func (u ServiceUse) Records() bool { return u.Record == nil || *u.Record }

// ServiceNames returns the services a node uses, sorted.
func (n Node) ServiceNames() []string {
	names := make([]string, 0, len(n.Uses))
	for k := range n.Uses {
		names = append(names, k)
	}
	sort.Strings(names)
	return names
}

var envName = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`)

func validateService(node string, v any) []string {
	var problems []string
	add := func(format string, args ...any) {
		problems = append(problems, fmt.Sprintf("nodes.%s.service"+format, append([]any{node}, args...)...))
	}
	s, ok := v.(map[string]any)
	if !ok {
		return []string{fmt.Sprintf("nodes.%s.service must be an object", node)}
	}
	port, _ := s["port"].(map[string]any)
	if env, _ := port["env"].(string); !envName.MatchString(env) {
		add(".port.env must name an environment variable (the core passes the port through it)")
	}
	ready, ok := s["ready"].(map[string]any)
	if !ok {
		add(".ready must be an object: {http: PATH}, {tcp: true} or {log: REGEX}")
	} else {
		kinds := 0
		if p, present := ready["http"]; present {
			kinds++
			if ps, _ := p.(string); !strings.HasPrefix(ps, "/") {
				add(".ready.http must be a path starting with /")
			}
		}
		if t, present := ready["tcp"]; present {
			kinds++
			if b, _ := t.(bool); !b {
				add(".ready.tcp must be true")
			}
		}
		if l, present := ready["log"]; present {
			kinds++
			ls, _ := l.(string)
			if _, err := regexp.Compile(ls); err != nil || ls == "" {
				add(".ready.log must be a regular expression")
			}
		}
		if kinds != 1 {
			add(".ready must have exactly one of http, tcp, log")
		}
	}
	if t, present := s["start_timeout_s"]; present && !positiveNumber(t) {
		add(".start_timeout_s must be a positive number")
	}
	return problems
}

// positiveNumber accepts what a spec decodes to (json.Number with UseNumber, or float64).
func positiveNumber(v any) bool {
	switch n := v.(type) {
	case float64:
		return n > 0
	case json.Number:
		f, err := n.Float64()
		return err == nil && f > 0
	}
	return false
}

func validateUses(node string, v any, nodes map[string]any) []string {
	uses, ok := v.(map[string]any)
	if !ok {
		return []string{fmt.Sprintf("nodes.%s.uses must be an object", node)}
	}
	var problems []string
	for _, name := range sortedKeys(uses) {
		at := fmt.Sprintf("nodes.%s.uses.%s", node, name)
		u, ok := uses[name].(map[string]any)
		if !ok {
			problems = append(problems, at+" must be an object")
			continue
		}
		if env, _ := u["env"].(string); !envName.MatchString(env) {
			problems = append(problems, at+".env must name an environment variable (it gets the base URL)")
		}
		if n, _ := u["node"].(string); n != "" {
			target, _ := nodes[n].(map[string]any)
			if _, isService := target["service"].(map[string]any); !isService {
				problems = append(problems, fmt.Sprintf("%s.node: %q is not a service node of this project", at, n))
			}
		}
		if e, _ := u["endpoint"].(string); e != "" {
			if p, err := url.Parse(e); err != nil || (p.Scheme != "http" && p.Scheme != "https") || p.Host == "" {
				problems = append(problems, at+".endpoint must be an http(s) URL")
			}
		}
		if id, _ := u["identity"].(string); id != "" && id != IdentityOff && !strings.HasPrefix(id, "sha256:") {
			problems = append(problems, at+`.identity must be "sha256:..." or "off"`)
		}
	}
	return problems
}
