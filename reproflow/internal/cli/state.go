package cli

// State: an artifact a node reads and writes (an index it extends, a
// checkpoint it resumes from, an answer cache). Each run records the state's
// fingerprint before and after, and snapshots both in the Nix store, so a
// replay can start from the same state (`--restore-state`).

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"reproflow/internal/nix"
	"reproflow/internal/runlog"
)

// addSnapshotRoots keeps a run's state snapshots from Nix garbage collection
// while its runlog's directory keeps the roots (delete them to release).
func addSnapshotRoots(runlogPath string, records map[string]runlog.ArtifactRecord) {
	dir := filepath.Join(filepath.Dir(runlogPath), "gcroots")
	base := strings.TrimSuffix(filepath.Base(runlogPath), ".runlog.json")
	for _, name := range sortedRecordNames(records) {
		r := records[name]
		for _, snap := range []struct{ which, path string }{{"before", r.BeforeSnapshot}, {"after", r.Snapshot}} {
			if snap.path == "" {
				continue
			}
			if err := os.MkdirAll(dir, 0o755); err != nil {
				return
			}
			root := filepath.Join(dir, base+"-"+storeName(name)+"-"+snap.which)
			if _, err := nix.RunExternalCapture("nix-store", "--add-root", root, "--realise", snap.path); err != nil {
				logf("WARNING: state %s: snapshot %s is not protected from garbage collection: %v", name, snap.path, err)
			}
		}
	}
}

// replayStates compares each state's current content with the state the
// replayed run started from. restore: bring that state back first (the current
// one is moved aside, never deleted). Returns warnings.
func replayStates(plans []*artifactPlan, recorded map[string]runlog.ArtifactRecord, restore bool) ([]string, error) {
	var warnings []string
	for _, p := range plans {
		r, ok := recorded[p.name]
		if p.state == nil || !ok || r.Role != "state" {
			continue
		}
		current := p.state.Fingerprint
		if p.state.Status == "missing" {
			current = "absent"
		}
		if current == r.Before {
			continue
		}
		if !restore {
			warnings = append(warnings, fmt.Sprintf("state %s: %s is %s now, the replayed run started from %s; "+
				"--restore-state starts from the recorded state", p.name, p.path, shortFingerprint(current), shortFingerprint(r.Before)))
			continue
		}
		if r.Before != "absent" && r.BeforeSnapshot == "" {
			return nil, fmt.Errorf("--restore-state: state %s has no snapshot in the replayed run (snapshot = false?)", p.name)
		}
		if r.BeforeSnapshot != "" {
			if _, err := os.Stat(r.BeforeSnapshot); err != nil {
				return nil, fmt.Errorf("--restore-state: snapshot of state %s is gone (%s)", p.name, r.BeforeSnapshot)
			}
		}
		if p.state.Status != "missing" {
			aside := p.path + ".reproflow-replaced-" + time.Now().UTC().Format("20060102T150405Z")
			if err := os.Rename(p.path, aside); err != nil {
				return nil, fmt.Errorf("--restore-state: %w", err)
			}
			logf("State %s: moved the current %s aside to %s", p.name, p.path, aside)
		}
		if r.Before != "absent" {
			if err := os.MkdirAll(filepath.Dir(p.path), 0o755); err != nil {
				return nil, err
			}
			// A writable copy: the node changes its state; the snapshot stays as it is.
			if out, err := exec.Command("cp", "-r", "--no-preserve=mode,ownership", r.BeforeSnapshot, p.path).CombinedOutput(); err != nil {
				return nil, fmt.Errorf("--restore-state: copying %s: %v %s", r.BeforeSnapshot, err, out)
			}
			_ = exec.Command("chmod", "-R", "u+w", p.path).Run()
		}
		logf("State %s: restored the state the replayed run started from (%s)", p.name, shortFingerprint(r.Before))
		p.fingerprintState()
	}
	return warnings, nil
}
