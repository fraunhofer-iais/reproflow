package artifacts

import (
	"os"
	"path/filepath"
	"testing"

	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

func noEnv(string) (string, bool) { return "", false }

func TestResolve(t *testing.T) {
	cases := []struct {
		name string
		b    spec.IOBinding
		args []string
		env  Lookup
		want string
		ok   bool
	}{
		{"arg with file", spec.IOBinding{Arg: "--out-dir", File: "model.npy"}, []string{"--out-dir", "out/s1"}, noEnv, "/w/out/s1/model.npy", true},
		{"arg=value", spec.IOBinding{Arg: "--model"}, []string{"--model=/data/m.npy"}, noEnv, "/data/m.npy", true},
		{"arg missing, default", spec.IOBinding{Arg: "--out-dir", File: "m.npy", Default: "out"}, nil, noEnv, "/w/out/m.npy", true},
		{"arg missing, no default", spec.IOBinding{Arg: "--out-dir"}, []string{"--seed", "1"}, noEnv, "", false},
		{"env", spec.IOBinding{Env: "MODEL"}, nil, func(n string) (string, bool) { return "m.npy", n == "MODEL" }, "/w/m.npy", true},
		{"fixed path", spec.IOBinding{Path: "/data/out/model.npy"}, nil, noEnv, "/data/out/model.npy", true},
	}
	for _, c := range cases {
		got, ok := Resolve(c.b, c.args, c.env, "/w")
		if got != c.want || ok != c.ok {
			t.Errorf("%s: got (%q, %v), want (%q, %v)", c.name, got, ok, c.want, c.ok)
		}
	}
}

func write(t *testing.T, path, content string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestCanonicalJSONIgnoresKeyOrderAndWhitespace(t *testing.T) {
	dir := t.TempDir()
	a, b := filepath.Join(dir, "a.json"), filepath.Join(dir, "b.json")
	write(t, a, `{"acc": 0.96, "n": [1, 2]}`)
	write(t, b, "{\n  \"n\": [1,2],\n  \"acc\": 0.96\n}\n")
	art := spec.Artifact{Kind: "file", Fingerprint: "canonical_json"}
	ra := Fingerprint("output", art, spec.IOBinding{}, a)
	rb := Fingerprint("output", art, spec.IOBinding{}, b)
	if ra.Status != "ok" || ra.Fingerprint != rb.Fingerprint {
		t.Fatalf("want equal fingerprints, got %+v vs %+v", ra, rb)
	}
	write(t, b, `{"acc": 0.97, "n": [1, 2]}`)
	if Fingerprint("output", art, spec.IOBinding{}, b).Fingerprint == ra.Fingerprint {
		t.Fatal("different content must give a different fingerprint")
	}
	write(t, b, `not json`)
	if r := Fingerprint("output", art, spec.IOBinding{}, b); r.Status != "error" {
		t.Fatalf("invalid JSON: want status error, got %+v", r)
	}
}

func TestManifestAndMetadata(t *testing.T) {
	d1, d2 := t.TempDir(), t.TempDir()
	for _, d := range []string{d1, d2} {
		write(t, filepath.Join(d, "x.txt"), "x")
		write(t, filepath.Join(d, "sub", "y.txt"), "yy")
	}
	dir := spec.Artifact{Kind: "dir", Fingerprint: "sha256"} // a dir falls back to manifest
	r1 := Fingerprint("input", dir, spec.IOBinding{}, d1)
	r2 := Fingerprint("input", dir, spec.IOBinding{}, d2)
	if r1.Strategy != "manifest" || r1.Fingerprint != r2.Fingerprint || r1.Files != 2 || r1.Bytes != 3 {
		t.Fatalf("manifest: %+v vs %+v", r1, r2)
	}
	write(t, filepath.Join(d2, "x.txt"), "z") // same size, other content
	meta := spec.Artifact{Kind: "dir", Fingerprint: "metadata"}
	if Fingerprint("input", dir, spec.IOBinding{}, d2).Fingerprint == r1.Fingerprint {
		t.Fatal("manifest must see content changes")
	}
	if Fingerprint("input", meta, spec.IOBinding{}, d1).Fingerprint != Fingerprint("input", meta, spec.IOBinding{}, d2).Fingerprint {
		t.Fatal("metadata only looks at paths and sizes")
	}
}

func TestFingerprintStatus(t *testing.T) {
	dir := t.TempDir()
	if r := Fingerprint("output", spec.Artifact{Kind: "file"}, spec.IOBinding{}, filepath.Join(dir, "nope")); r.Status != "missing" {
		t.Fatalf("want missing, got %+v", r)
	}
	if r := Fingerprint("output", spec.Artifact{Kind: "file"}, spec.IOBinding{}, dir); r.Status != "error" {
		t.Fatalf("a directory for a file artifact: want error, got %+v", r)
	}
}

func TestCompare(t *testing.T) {
	ok := func(f string) runlog.ArtifactRecord {
		return runlog.ArtifactRecord{Status: "ok", Strategy: "sha256", Fingerprint: f}
	}
	got := Compare(
		map[string]runlog.ArtifactRecord{"a": ok("1"), "b": ok("2"), "c": {Status: "missing"}},
		map[string]runlog.ArtifactRecord{"a": ok("1"), "b": ok("3"), "c": ok("4"), "d": ok("5")},
	)
	want := map[string]string{"a": "identical", "b": "differs", "c": "not_comparable", "d": "not_comparable"}
	for k, v := range want {
		if got[k] != v {
			t.Errorf("%s: got %q, want %q", k, got[k], v)
		}
	}
}
