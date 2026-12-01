package cli

// Services a client node uses (`uses` in the spec; docs/service_nodes.md).
//
// `reproflow run` never starts a service. Per used service it
//   - resolves the endpoint: --service NAME=URL, else the spec's endpoint, else
//     a running `reproflow serve` of the named node of this project;
//   - fetches the identity document (waiting while the gateway reports
//     "starting") and checks a pinned identity;
//   - starts a recorder (netrec, reverse mode) and passes its URL to the node;
//     the traffic is keyed by service name, so a replay doesn't depend on where
//     the service ran, and each response's identity and instance are kept.
// Replaying a runlog answers from its recordings; --service replays the client
// against a live service instead. Every step has an opt-out, recorded in the runlog.

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"sort"
	"strings"
	"time"

	"reproflow/internal/netrec"
	"reproflow/internal/runlog"
	"reproflow/internal/service"
	"reproflow/internal/spec"
)

// serviceFlags: the client-side run options.
type serviceFlags struct {
	endpoints           map[string]string // --service NAME=URL
	noIdentity          bool              // --no-service-identity
	noRecord            bool              // --no-service-record
	allowIdentityChange bool              // --allow-identity-change
}

// serviceWait: how long a client waits for a gateway that reports "starting".
var serviceWait = 10 * time.Minute

type useSession struct {
	name   string
	rec    *runlog.ServiceUse
	proxy  *netrec.Proxy
	dir    string
	source string
}

type serviceUses struct {
	sessions []*useSession
}

func (f serviceFlags) unknown(node spec.Node) error {
	for name := range f.endpoints {
		if _, ok := node.Uses[name]; !ok {
			return fmt.Errorf("--service %s: the node uses no service %q (it uses: %s)", name, name, strings.Join(node.ServiceNames(), ", "))
		}
	}
	return nil
}

// startServiceUses prepares every used service and returns the env the node gets.
func startServiceUses(ct *compiledTarget, node spec.Node, f serviceFlags, replayed map[string]*runlog.ServiceUse,
	netFlag, runlogOut string) (*serviceUses, map[string]string, []string, error) {
	if len(node.Uses) == 0 {
		if len(f.endpoints) > 0 {
			return nil, nil, nil, fmt.Errorf("--service: node %q uses no services", ct.Node)
		}
		return nil, nil, nil, nil
	}
	if err := f.unknown(node); err != nil {
		return nil, nil, nil, err
	}
	su := &serviceUses{}
	env := map[string]string{}
	var warnings []string
	for _, name := range node.ServiceNames() {
		use := node.Uses[name]
		s, base, w, err := startUse(ct, name, use, f, replayed[name], netFlag, runlogOut)
		if err != nil {
			su.stop() // the ones already started
			return nil, nil, nil, fmt.Errorf("service %s: %w", name, err)
		}
		warnings = append(warnings, w...)
		su.sessions = append(su.sessions, s)
		env[use.Env] = strings.TrimSuffix(base, "/") + use.Path
	}
	return su, env, warnings, nil
}

func startUse(ct *compiledTarget, name string, use spec.ServiceUse, f serviceFlags, replayed *runlog.ServiceUse,
	netFlag, runlogOut string) (*useSession, string, []string, error) {
	rec := &runlog.ServiceUse{Env: use.Env, Pin: pinOf(use)}
	s := &useSession{name: name, rec: rec}
	var warnings []string

	// Replay: answer from the replayed run's recording, unless --service asks for a live endpoint.
	if replayed != nil && replayed.Traffic != nil && replayed.Traffic.Recording != "" && f.endpoints[name] == "" {
		if _, err := os.Stat(replayed.Traffic.Recording); err != nil {
			return nil, "", nil, fmt.Errorf("the replayed run's recording %s is gone; pass --service %s=URL to run against a live service", replayed.Traffic.Recording, name)
		}
		s.source = replayed.Traffic.Recording
		mode := netrec.Replay
		if netFlag == netrec.RecordMissing {
			mode = netrec.RecordMissing
		}
		rec.Endpoint, rec.EndpointSource = replayed.Endpoint, "recording ("+mode+")"
		rec.IdentityCheck, rec.Identity, rec.Document = "from the recording", replayed.Identity, replayed.Document
		var upstream *url.URL
		if mode == netrec.RecordMissing {
			endpoint, source, err := resolveEndpoint(ct, name, use, f)
			if err != nil {
				return nil, "", nil, fmt.Errorf("--net record-missing needs the live service for what the recording lacks: %w", err)
			}
			rec.Endpoint, rec.EndpointSource = endpoint, source+", answering from the recording first"
			upstream, _ = url.Parse(endpoint)
		}
		base, err := s.startRecorder(mode, upstream, runlogOut)
		if err != nil {
			return nil, "", nil, err
		}
		logf("Service %s: %s, answering from %s", name, mode, s.source)
		return s, base, nil, nil
	}

	endpoint, source, err := resolveEndpoint(ct, name, use, f)
	if err != nil {
		return nil, "", nil, err
	}
	rec.Endpoint, rec.EndpointSource = endpoint, source

	// Identity.
	switch {
	case f.noIdentity:
		rec.IdentityCheck = "off (--no-service-identity)"
	case use.Identity == spec.IdentityOff:
		rec.IdentityCheck = "off (uses." + name + ".identity = off)"
	default:
		doc, err := fetchIdentity(endpoint)
		if err != nil {
			return nil, "", nil, err
		}
		rec.IdentityCheck, rec.Identity, rec.Document = "checked", doc.Identity, doc
		if rec.Pin != "" {
			if doc.Identity == rec.Pin {
				rec.PinStatus = "match"
			} else if f.allowIdentityChange {
				rec.PinStatus = "mismatch (allowed)"
				warnings = append(warnings, fmt.Sprintf("service %s: identity %s differs from the pinned %s (--allow-identity-change)", name, doc.Identity, rec.Pin))
			} else {
				return nil, "", nil, fmt.Errorf("the endpoint serves identity %s, the node pins %s.\n"+
					"  What runs there: project %s, node %s, spec %s.\n"+
					"  Update the pin, or pass --allow-identity-change to run anyway (recorded)",
					doc.Identity, rec.Pin, doc.What.Project, doc.What.Node, doc.What.SpecDigest)
			}
		}
		if use.Node != "" && doc.What.SpecDigest != ct.Spec.SpecDigest {
			warnings = append(warnings, fmt.Sprintf("service %s was started from another version of this project (spec %s, this one %s); restart `reproflow serve .#%s`",
				name, doc.What.SpecDigest, ct.Spec.SpecDigest, use.Node))
		}
		logf("Service %s: %s (%s), identity %s", name, endpoint, source, doc.Identity)
	}

	// Recording.
	switch {
	case f.noRecord:
		rec.RecordingOff = "--no-service-record"
	case !use.Records():
		rec.RecordingOff = "uses." + name + ".record = false"
	}
	if rec.RecordingOff != "" {
		warnings = append(warnings, fmt.Sprintf("service %s: traffic not recorded (%s); this run can't be replayed without the service", name, rec.RecordingOff))
		return s, endpoint, warnings, nil
	}
	upstream, _ := url.Parse(endpoint)
	base, err := s.startRecorder(netrec.Record, upstream, runlogOut)
	if err != nil {
		return nil, "", nil, err
	}
	return s, base, warnings, nil
}

func pinOf(use spec.ServiceUse) string {
	if strings.HasPrefix(use.Identity, "sha256:") {
		return use.Identity
	}
	return ""
}

// resolveEndpoint: --service, else the spec's endpoint, else a running `reproflow serve`.
func resolveEndpoint(ct *compiledTarget, name string, use spec.ServiceUse, f serviceFlags) (string, string, error) {
	if e := f.endpoints[name]; e != "" {
		return e, "--service", nil
	}
	if use.Endpoint != "" {
		return use.Endpoint, "spec", nil
	}
	if use.Node != "" {
		if reg, ok := findRegistration(ct.Dir, use.Node); ok {
			return reg.URL, "reproflow serve .#" + use.Node + " (run " + reg.RunID + ")", nil
		}
		return "", "", fmt.Errorf("no endpoint: node %s isn't being served; start it with `reproflow serve .#%s` (another terminal), or pass --service %s=URL",
			use.Node, use.Node, name)
	}
	return "", "", fmt.Errorf("no endpoint: pass --service %s=URL (the spec names neither an endpoint nor a node)", name)
}

// fetchIdentity gets the identity document, waiting while the gateway reports "starting".
func fetchIdentity(endpoint string) (*service.Document, error) {
	u := strings.TrimSuffix(endpoint, "/") + service.WellKnownPath
	client := &http.Client{Timeout: 30 * time.Second}
	deadline := time.Now().Add(serviceWait)
	waiting := false
	for {
		resp, err := client.Get(u)
		if err != nil {
			return nil, fmt.Errorf("%s: %v (is the service running?)", endpoint, err)
		}
		data, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
		resp.Body.Close()
		var doc service.Document
		parsed := json.Unmarshal(data, &doc) == nil && doc.Schema == service.Schema
		switch {
		case parsed && resp.StatusCode == http.StatusOK:
			return &doc, nil
		case parsed && resp.StatusCode == http.StatusServiceUnavailable && time.Now().Before(deadline):
			if !waiting {
				logf("Service at %s is starting; waiting (up to %s)", endpoint, serviceWait)
				waiting = true
			}
			time.Sleep(2 * time.Second)
		case parsed:
			return nil, fmt.Errorf("%s: the service didn't become ready (identity endpoint: HTTP %d)", endpoint, resp.StatusCode)
		default:
			return nil, fmt.Errorf("%s publishes no reproflow identity (GET %s: HTTP %d).\n"+
				"  Services started with `reproflow serve` publish one. To use this endpoint anyway (recorded as such),\n"+
				"  pass --no-service-identity or set uses.<name>.identity = \"off\"", endpoint, service.WellKnownPath, resp.StatusCode)
		}
	}
}

func (s *useSession) startRecorder(mode string, upstream *url.URL, runlogOut string) (string, error) {
	var src, out *netrec.Recording
	var err error
	if s.source != "" {
		if src, err = netrec.Load(s.source); err != nil {
			return "", fmt.Errorf("recording %s: %w", s.source, err)
		}
	}
	if mode != netrec.Replay {
		s.dir = strings.TrimSuffix(runlogOut, ".runlog.json") + ".svc-" + s.name
		if runlogOut == "" {
			if s.dir, err = os.MkdirTemp("", "reproflow-svc-"); err != nil {
				return "", err
			}
		}
		if mode == netrec.RecordMissing {
			if out, err = copyRecording(s.source, s.dir); err != nil {
				return "", err
			}
		} else {
			out = netrec.NewRecording(s.dir)
		}
	}
	if s.proxy, err = netrec.New(mode, src, out); err != nil {
		return "", err
	}
	s.rec.Traffic = &runlog.Network{Mode: mode, Source: s.source}
	return s.proxy.StartReverse(s.name, upstream)
}

func copyRecording(from, to string) (*netrec.Recording, error) {
	src, err := netrec.Load(from)
	if err != nil {
		return nil, err
	}
	out := netrec.NewRecording(to)
	if err := out.CopyFrom(src); err != nil {
		return nil, err
	}
	return out, nil
}

// stop ends the recorders and returns the runlog's services section and warnings.
func (su *serviceUses) stop() (map[string]*runlog.ServiceUse, []string) {
	if su == nil {
		return nil, nil
	}
	out := map[string]*runlog.ServiceUse{}
	var warnings []string
	for _, s := range su.sessions {
		out[s.name] = s.rec
		if s.proxy == nil {
			continue
		}
		sum, err := s.proxy.Stop()
		if err != nil {
			warnings = append(warnings, fmt.Sprintf("service %s: recording incomplete: %v", s.name, err))
		}
		t := s.rec.Traffic
		t.Summary = sum
		var entries []netrec.Entry
		if s.proxy.Out != nil {
			fp, err := s.proxy.Out.Save()
			if err != nil {
				warnings = append(warnings, fmt.Sprintf("service %s: recording not saved: %v", s.name, err))
			} else {
				t.Recording, t.Fingerprint = s.dir, fp
			}
			entries = s.proxy.Out.Entries
		} else if s.proxy.Source != nil {
			t.Fingerprint = recordingFingerprint(s.source)
			entries = s.proxy.Source.Entries
		}
		s.rec.IdentitiesSeen, s.rec.InstancesSeen = seenIn(entries)
		if len(s.rec.IdentitiesSeen) > 1 {
			warnings = append(warnings, fmt.Sprintf("service %s changed during the run: responses came from identities %s",
				s.name, strings.Join(s.rec.IdentitiesSeen, ", ")))
		}
		if len(s.rec.IdentitiesSeen) == 1 && s.rec.Identity != "" && s.rec.IdentitiesSeen[0] != s.rec.Identity {
			warnings = append(warnings, fmt.Sprintf("service %s: responses came from identity %s, not %s as announced at the start",
				s.name, s.rec.IdentitiesSeen[0], s.rec.Identity))
		}
		for _, m := range sum.Misses {
			warnings = append(warnings, fmt.Sprintf("service %s: replay: no recorded response for %s", s.name, m))
		}
		msg := fmt.Sprintf("Service %s: %d requests", s.name, sum.Requests)
		if sum.Recorded > 0 {
			msg += fmt.Sprintf(", %d recorded", sum.Recorded)
		}
		if sum.Replayed > 0 {
			msg += fmt.Sprintf(", %d replayed", sum.Replayed)
		}
		logf("%s", msg)
	}
	return out, warnings
}

func seenIn(entries []netrec.Entry) (identities, instances []string) {
	ids, insts := map[string]bool{}, map[string]bool{}
	for _, e := range entries {
		if e.ServiceIdentity != "" {
			ids[e.ServiceIdentity] = true
		}
		if e.ServiceInstance != "" {
			insts[e.ServiceInstance] = true
		}
	}
	return sortedSet(ids), sortedSet(insts)
}

func sortedSet(m map[string]bool) []string {
	if len(m) == 0 {
		return nil
	}
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}
