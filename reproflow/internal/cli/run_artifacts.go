package cli

// Artifacts of compiled nodes: resolve the paths their bindings point to,
// fingerprint inputs before and outputs after the run, record both in the runlog.

import (
	"fmt"
	"path/filepath"
	"sort"
	"strings"

	"reproflow/internal/artifacts"
	"reproflow/internal/nix"
	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

type artifactPlan struct {
	name, role string // role: input | output | state (read and written by the node)
	art        spec.Artifact
	binding    spec.IOBinding
	bound      bool
	path       string // host path; "" if unresolved or not reachable from the host
	status     string // set when there is nothing to fingerprint
	before     artifacts.Stamp
	record     *runlog.ArtifactRecord
	state      *runlog.ArtifactRecord // state: its fingerprint (and snapshot) before the run
}

// snapshotState adds a state's content to the Nix store (content-addressed:
// the same content is stored once) and returns its store path.
var snapshotState = func(path, name string) (string, error) {
	return nix.RunCapture(nix.ModeNix, "store", "add-path", path, "--name", "reproflow-state-"+storeName(name))
}

func storeName(s string) string {
	return unsafeKeyChars.ReplaceAllString(s, "_")
}

// planArtifacts resolves the node's artifacts for a run. hostPath maps a path as
// the node sees it to the host (identity for host runs; the out mount for containers).
func planArtifacts(s *spec.Spec, nodeName string, args []string, env artifacts.Lookup, cwd string,
	hostPath func(string) (string, bool)) []*artifactPlan {
	node := s.Nodes[nodeName]
	var plans []*artifactPlan
	seen := map[string]bool{}
	add := func(name, role string) {
		if seen[name] {
			return
		}
		seen[name] = true
		p := &artifactPlan{name: name, role: role, art: s.Artifacts[name]}
		if src := p.art.Source; src != nil {
			// Pinned remote input: provided by the node's environment, identified by its digest.
			where := "nix store"
			if !src.Store {
				where = "verified cache"
			}
			p.record = &runlog.ArtifactRecord{Role: role, Kind: p.art.Kind, Binding: "env:" + src.Env, Status: "pinned",
				Strategy: "source", Fingerprint: src.Digest, Source: src.Ref + " (" + where + ")"}
			plans = append(plans, p)
			return
		}
		p.binding, p.bound = node.Bindings[name]
		switch path, ok := artifacts.Resolve(p.binding, args, env, cwd); {
		case !p.bound:
			p.status = "unbound"
		case !ok:
			p.status = "unresolved"
		default:
			if p.path, ok = hostPath(path); !ok {
				p.status, p.path = "not_on_host", path
			}
		}
		plans = append(plans, p)
	}
	// Outputs first: an artifact a node both reads and writes is its state.
	reads := map[string]bool{}
	for _, name := range node.Inputs {
		reads[name] = true
	}
	for _, name := range node.Outputs {
		if reads[name] {
			add(name, "state")
		} else {
			add(name, "output")
		}
	}
	for _, name := range node.Inputs {
		add(name, "input")
	}
	for _, p := range plans {
		if p.status == "" && p.record == nil {
			switch p.role {
			case "input":
				rec := artifacts.Fingerprint(p.role, p.art, p.binding, p.path)
				p.record = &rec
			case "state":
				p.fingerprintState()
			default:
				p.before = artifacts.StampOf(p.path)
			}
		}
	}
	return plans
}

// fingerprintState records a state's fingerprint and snapshot before the run.
func (p *artifactPlan) fingerprintState() {
	rec := artifacts.Fingerprint(p.role, p.art, p.binding, p.path)
	if rec.Status == "ok" && p.art.Snapshots() {
		if snap, err := snapshotState(p.path, p.name); err == nil {
			rec.Snapshot = snap
		} else {
			logf("WARNING: state %s: no snapshot of %s: %v", p.name, p.path, err)
		}
	}
	p.state = &rec
}

// finishArtifacts fingerprints the outputs after the run and returns all records.
func finishArtifacts(plans []*artifactPlan) map[string]runlog.ArtifactRecord {
	if len(plans) == 0 {
		return nil
	}
	out := map[string]runlog.ArtifactRecord{}
	for _, p := range plans {
		switch {
		case p.record != nil:
			out[p.name] = *p.record
		case p.status != "":
			rec := runlog.ArtifactRecord{Role: p.role, Kind: p.art.Kind, Path: p.path, Status: p.status}
			if p.bound {
				rec.Binding = p.binding.Describe()
			}
			out[p.name] = rec
		case p.state != nil:
			rec := artifacts.Fingerprint(p.role, p.art, p.binding, p.path)
			rec.Before, rec.BeforeSnapshot = p.state.Fingerprint, p.state.Snapshot
			if p.state.Status == "missing" {
				rec.Before = "absent" // the run created it
			}
			if rec.Status == "ok" && p.art.Snapshots() {
				if rec.Fingerprint == p.state.Fingerprint && p.state.Snapshot != "" {
					rec.Snapshot = p.state.Snapshot // unchanged
				} else if snap, err := snapshotState(p.path, p.name); err == nil {
					rec.Snapshot = snap
				} else {
					logf("WARNING: state %s: no snapshot of %s: %v", p.name, p.path, err)
				}
			}
			out[p.name] = rec
		default:
			rec := artifacts.Fingerprint(p.role, p.art, p.binding, p.path)
			if after := artifacts.StampOf(p.path); rec.Status == "ok" && p.before.Exists &&
				after.ModTime.Equal(p.before.ModTime) && after.Size == p.before.Size {
				rec.Status = "stale" // there before the run and not rewritten by it
			}
			out[p.name] = rec
		}
	}
	return out
}

// artifactWarnings turns problems with bound artifacts into runlog warnings.
func artifactWarnings(records map[string]runlog.ArtifactRecord) []string {
	var w []string
	for _, name := range sortedRecordNames(records) {
		r := records[name]
		switch r.Status {
		case "missing":
			w = append(w, fmt.Sprintf("%s %s: %s does not exist", r.Role, name, r.Path))
		case "stale":
			w = append(w, fmt.Sprintf("output %s: %s was not rewritten by this run (fingerprint is of an older file)", name, r.Path))
		case "error":
			w = append(w, fmt.Sprintf("%s %s: %s", r.Role, name, r.Error))
		case "unresolved":
			w = append(w, fmt.Sprintf("%s %s: %s is not set and has no default, so it was not fingerprinted", r.Role, name, r.Binding))
		}
	}
	return w
}

func logArtifacts(records map[string]runlog.ArtifactRecord, comparison map[string]string) {
	if len(records) == 0 {
		return
	}
	cwd := mustGetwd()
	logf("Artifacts:")
	for _, name := range sortedRecordNames(records) {
		r := records[name]
		path := r.Path
		if rel, err := filepath.Rel(cwd, path); err == nil && !strings.HasPrefix(rel, "..") {
			path = rel
		}
		what := r.Status
		switch r.Status {
		case "ok":
			what = shortFingerprint(r.Fingerprint) + " (" + r.Strategy + ")"
		case "pinned":
			what, path = shortFingerprint(r.Fingerprint)+" (pinned)", r.Source
		}
		if r.Role == "state" && r.Status == "ok" {
			what += "  from " + shortFingerprint(r.Before)
		}
		if c, ok := comparison[name]; ok {
			what += "  " + c + " vs. replayed run"
		}
		if path == "" {
			path = "-"
		}
		logf("  %-6s %-16s %-36s %s", r.Role, name, path, what)
	}
}

func shortFingerprint(f string) string {
	if v, ok := strings.CutPrefix(f, "sha256:"); ok && len(v) > 16 {
		return "sha256:" + v[:16]
	}
	return f
}

func sortedRecordNames(m map[string]runlog.ArtifactRecord) []string {
	names := make([]string, 0, len(m))
	for k := range m {
		names = append(names, k)
	}
	sort.Slice(names, func(i, j int) bool {
		// inputs first, then outputs; by name within each
		if m[names[i]].Role != m[names[j]].Role {
			return m[names[i]].Role == "input"
		}
		return names[i] < names[j]
	})
	return names
}

func identityPath(p string) (string, bool) { return p, true }

// envLookup returns the env a compiled node sees: channel values (options,
// overrides) over its baked env, then (inherit mode) the host env.
func envLookup(layers ...map[string]string) artifacts.Lookup {
	return func(name string) (string, bool) {
		for _, l := range layers {
			if v, ok := l[name]; ok {
				return v, true
			}
		}
		return "", false
	}
}
