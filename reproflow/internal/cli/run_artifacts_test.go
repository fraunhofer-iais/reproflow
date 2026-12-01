package cli

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"reproflow/internal/artifacts"
	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

func artifactSpec() *spec.Spec {
	return &spec.Spec{
		Artifacts: map[string]spec.Artifact{
			"model": {Kind: "file", Fingerprint: "sha256"},
			"data":  {Kind: "file", Fingerprint: "sha256"},
			"notes": {Kind: "file"},
		},
		Nodes: map[string]spec.Node{"train": {
			Inputs:  []string{"data"},
			Outputs: []string{"model", "notes"},
			Bindings: map[string]spec.IOBinding{
				"model": {Arg: "--out-dir", File: "model.npy"},
				"data":  {Env: "DATA"},
			},
		}},
	}
}

func TestArtifactsStaleAndUnbound(t *testing.T) {
	dir := t.TempDir()
	model := filepath.Join(dir, "out", "model.npy")
	_ = os.MkdirAll(filepath.Dir(model), 0o755)
	_ = os.WriteFile(model, []byte("old"), 0o644)
	_ = os.WriteFile(filepath.Join(dir, "data.csv"), []byte("1,2"), 0o644)

	env := envLookup(map[string]string{"DATA": "data.csv"})
	plans := planArtifacts(artifactSpec(), "train", []string{"--out-dir", "out"}, env, dir, identityPath)
	// the "run" writes nothing
	recs := finishArtifacts(plans)
	if recs["model"].Status != "stale" {
		t.Errorf("model not rewritten: want stale, got %+v", recs["model"])
	}
	if recs["data"].Status != "ok" || recs["data"].Role != "input" {
		t.Errorf("data: want ok input, got %+v", recs["data"])
	}
	if recs["notes"].Status != "unbound" {
		t.Errorf("notes: want unbound, got %+v", recs["notes"])
	}
	if len(artifactWarnings(recs)) != 1 {
		t.Errorf("want one warning (stale model), got %v", artifactWarnings(recs))
	}

	plans = planArtifacts(artifactSpec(), "train", []string{"--out-dir", "out"}, env, dir, identityPath)
	_ = os.WriteFile(model, []byte("new content"), 0o644) // the run rewrites it
	if r := finishArtifacts(plans)["model"]; r.Status != "ok" {
		t.Errorf("rewritten model: want ok, got %+v", r)
	}

	plans = planArtifacts(artifactSpec(), "train", nil, env, dir, identityPath)
	if r := finishArtifacts(plans)["model"]; r.Status != "unresolved" {
		t.Errorf("no --out-dir and no default: want unresolved, got %+v", r)
	}
}

func TestPinnedRemoteInput(t *testing.T) {
	s := &spec.Spec{
		Artifacts: map[string]spec.Artifact{
			"embedder": {Kind: "dir", Fingerprint: "source", Source: &spec.ArtifactSource{
				Type: "hf", Ref: "hf:org/model@abc1234", Digest: "sha256:0123", Store: true, Env: "RF_ARTIFACT_EMBEDDER"}},
		},
		Nodes: map[string]spec.Node{"train": {Inputs: []string{"embedder"}}},
	}
	plans := planArtifacts(s, "train", nil, envLookup(), t.TempDir(), identityPath)
	rec := finishArtifacts(plans)["embedder"]
	if rec.Status != "pinned" || rec.Fingerprint != "sha256:0123" || rec.Binding != "env:RF_ARTIFACT_EMBEDDER" ||
		rec.Source != "hf:org/model@abc1234 (nix store)" {
		t.Fatalf("unexpected record %+v", rec)
	}
	if c := artifacts.Compare(map[string]runlog.ArtifactRecord{"embedder": rec}, map[string]runlog.ArtifactRecord{"embedder": rec}); c["embedder"] != "identical" {
		t.Fatalf("pinned inputs should compare identical on replay, got %v", c)
	}
}

func TestStateArtifact(t *testing.T) {
	dir := t.TempDir()
	state := filepath.Join(dir, "index.json")
	if err := os.WriteFile(state, []byte(`{"n": 1}`), 0o644); err != nil {
		t.Fatal(err)
	}
	snapshots := 0
	orig := snapshotState
	snapshotState = func(path, name string) (string, error) { snapshots++; return "/nix/store/fake-" + name, nil }
	defer func() { snapshotState = orig }()
	s := &spec.Spec{
		Artifacts: map[string]spec.Artifact{"index": {Kind: "file", Fingerprint: "canonical_json"}},
		Nodes: map[string]spec.Node{"update": {Inputs: []string{"index"}, Outputs: []string{"index"},
			Bindings: map[string]spec.IOBinding{"index": {Path: state}}}},
	}
	plans := planArtifacts(s, "update", nil, envLookup(), dir, identityPath)
	if err := os.WriteFile(state, []byte(`{"n": 2}`), 0o644); err != nil { // the run changes its state
		t.Fatal(err)
	}
	rec := finishArtifacts(plans)["index"]
	if rec.Role != "state" || rec.Before == "" || rec.Before == rec.Fingerprint || rec.BeforeSnapshot == "" || rec.Snapshot == "" || snapshots != 2 {
		t.Fatalf("unexpected state record %+v (snapshots %d)", rec, snapshots)
	}
	// A replay from the same start compares the end states; from another start it says so.
	other := rec
	other.Before = "sha256:other"
	if c := artifacts.Compare(map[string]runlog.ArtifactRecord{"index": other}, map[string]runlog.ArtifactRecord{"index": rec}); c["index"] != "different_start_state" {
		t.Fatalf("got %v", c)
	}
	if c := artifacts.Compare(map[string]runlog.ArtifactRecord{"index": rec}, map[string]runlog.ArtifactRecord{"index": rec}); c["index"] != "identical" {
		t.Fatalf("got %v", c)
	}
}

func TestRedirectOutputs(t *testing.T) {
	cwd, dir := "/work/proj", t.TempDir()
	node := spec.Node{
		Inputs:  []string{"data", "index"},
		Outputs: []string{"model", "metrics", "report", "index", "plot"},
		Bindings: map[string]spec.IOBinding{
			"model":   {Arg: "--out-dir", File: "model.npy"},
			"metrics": {Arg: "--out-dir", File: "metrics.json"},
			"report":  {Env: "REPORT_PATH", Default: "report.md"},
			"index":   {Arg: "--index"},
			"plot":    {Path: "plots/loss.png"},
		},
	}
	args, opts, warnings, err := redirectOutputs(node, []string{"--out-dir", "/work/proj/out/t3", "--index", "idx", "--seed", "3"},
		map[string]string{}, dir, cwd)
	if err != nil {
		t.Fatal(err)
	}
	want := []string{"--out-dir", filepath.Join(dir, "out/t3"), "--index", "idx", "--seed", "3"}
	if strings.Join(args, " ") != strings.Join(want, " ") {
		t.Errorf("args %v, want %v", args, want)
	}
	if opts["REPORT_PATH"] != filepath.Join(dir, "report.md") {
		t.Errorf("env output not moved: %v", opts)
	}
	if len(warnings) != 1 || !strings.Contains(warnings[0], "plot") {
		t.Errorf("warnings %v", warnings)
	}
}
