package cli

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"reproflow/internal/plugin"
	"reproflow/internal/spec"
)

// testSpec builds a valid spec document with a correct digest.
func testSpec(t *testing.T, mutate func(map[string]any)) (map[string]any, []byte) {
	t.Helper()
	doc := map[string]any{
		"schema_version": spec.SchemaVersion,
		"plugin":         map[string]any{"name": "rf-py", "language": "python"},
		"project":        map[string]any{"name": "demo", "version": "0.1.0"},
		"environment":    map[string]any{"python": "python3"},
		"source":         map[string]any{"roots": []any{"src"}, "boundary_files": []any{"src/a.py", "pyproject.toml"}, "digest": "abc"},
		"artifacts":      map[string]any{"model": map[string]any{"kind": "file"}},
		"nodes": map[string]any{
			"train": map[string]any{"run": "pkg.train:main", "profile": nil, "inputs": []any{}, "outputs": []any{"model"}},
		},
		"default_node": "train",
		"container":    map[string]any{"image": "demo:0.1.0", "workdir": "/work", "entrypoints": map[string]any{"train": "/bin/train"}},
	}
	if mutate != nil {
		mutate(doc)
	}
	// Round-trip so the digest sees the same decoded types as Parse produces.
	data, _ := json.Marshal(doc)
	parsed, err := spec.Parse(data)
	if err != nil {
		t.Fatal(err)
	}
	doc["spec_digest"] = spec.Digest(parsed.Raw)
	data, _ = json.MarshalIndent(doc, "", "  ")
	return doc, data
}

func newProjectRepo(t *testing.T, trackAll bool) string {
	t.Helper()
	requireGit(t)
	dir := t.TempDir()
	for _, f := range []string{"src/a.py", "pyproject.toml"} {
		path := filepath.Join(dir, f)
		os.MkdirAll(filepath.Dir(path), 0o755)
		os.WriteFile(path, []byte("x\n"), 0o644)
	}
	os.WriteFile(filepath.Join(dir, ".gitignore"), []byte(".reproflow/\n"), 0o644)
	git(t, dir, "init")
	git(t, dir, "config", "user.email", "dev@example.com")
	git(t, dir, "config", "user.name", "Dev")
	if trackAll {
		git(t, dir, "add", "-A")
	} else {
		git(t, dir, "add", ".gitignore", "pyproject.toml")
	}
	git(t, dir, "commit", "-m", "init")
	return dir
}

func findingFor(findings []plugin.Finding, where string) plugin.Finding {
	for _, f := range findings {
		if f.Where == where {
			return f
		}
	}
	return plugin.Finding{}
}

func TestCoreChecksFreshProject(t *testing.T) {
	dir := newProjectRepo(t, true)
	_, fresh := testSpec(t, nil)
	findings := coreChecks(dir, fresh)
	if n := countErrors(findings); n != 0 {
		t.Fatalf("expected no errors, got %+v", findings)
	}
	if f := findingFor(findings, "git"); f.Level != "OK" {
		t.Fatalf("git: %+v", f)
	}
	if f := findingFor(findings, spec.FileName); f.Level != "INFO" {
		t.Fatalf("spec should be 'not generated yet': %+v", f)
	}
}

func TestCoreChecksReportsUntrackedAndUndeclared(t *testing.T) {
	dir := newProjectRepo(t, false)
	_, fresh := testSpec(t, func(d map[string]any) {
		d["nodes"].(map[string]any)["train"].(map[string]any)["inputs"] = []any{"dataset"}
	})
	findings := coreChecks(dir, fresh)
	if f := findingFor(findings, "git"); f.Level != "ERROR" || !strings.Contains(f.Msg, "src/a.py") {
		t.Fatalf("untracked boundary file must be an error: %+v", f)
	}
	if f := findingFor(findings, "nodes.train"); f.Level != "ERROR" || !strings.Contains(f.Msg, "dataset") {
		t.Fatalf("undeclared artifact must be an error: %+v", f)
	}
}

func TestCoreChecksDerivedFileStates(t *testing.T) {
	dir := newProjectRepo(t, true)
	doc, fresh := testSpec(t, nil)
	digest := doc["spec_digest"].(string)
	specPath := spec.Path(dir)
	flakePath := filepath.Join(dir, "flake.nix")

	// up to date
	os.WriteFile(specPath, fresh, 0o644)
	os.WriteFile(flakePath, []byte(spec.FlakeHeaderLine+"\n"+spec.FlakeDigestPrefix+digest+"\n{ }\n"), 0o644)
	findings := coreChecks(dir, fresh)
	if findingFor(findings, spec.FileName).Level != "OK" || findingFor(findings, "flake.nix").Level != "OK" {
		t.Fatalf("expected up to date: %+v", findings)
	}

	// stale: authored inputs changed, so the fresh spec differs from disk
	_, changed := testSpec(t, func(d map[string]any) {
		d["project"].(map[string]any)["version"] = "0.2.0"
	})
	findings = coreChecks(dir, changed)
	if f := findingFor(findings, spec.FileName); f.Level != "WARN" || !strings.Contains(f.Msg, "stale") {
		t.Fatalf("expected stale spec: %+v", f)
	}
	if f := findingFor(findings, "flake.nix"); f.Level != "WARN" || !strings.Contains(f.Msg, "stale") {
		t.Fatalf("expected stale flake: %+v", f)
	}

	// hand-edited: content no longer matches its own digest
	os.WriteFile(specPath, bytes.Replace(fresh, []byte(`"demo:0.1.0"`), []byte(`"demo:9.9.9"`), 1), 0o644)
	if f := findingFor(coreChecks(dir, fresh), spec.FileName); f.Level != "ERROR" || !strings.Contains(f.Msg, "hand-edited") {
		t.Fatalf("expected hand-edited error: %+v", f)
	}

	// hand-written flake
	os.WriteFile(flakePath, []byte("{ outputs = _: { }; }\n"), 0o644)
	if f := findingFor(coreChecks(dir, fresh), "flake.nix"); f.Level != "WARN" || !strings.Contains(f.Msg, "not generated") {
		t.Fatalf("expected hand-written flake warning: %+v", f)
	}
}

func TestCoreChecksInvalidSpec(t *testing.T) {
	dir := newProjectRepo(t, true)
	_, fresh := testSpec(t, func(d map[string]any) { delete(d, "container") })
	findings := coreChecks(dir, fresh)
	if f := findingFor(findings, "spec schema"); f.Level != "ERROR" || !strings.Contains(f.Msg, "container") {
		t.Fatalf("expected schema error: %+v", findings)
	}
}

func TestParseProjectFlags(t *testing.T) {
	f, err := parseProjectFlags("sail", []string{"--node", "evaluate", "--out=results"}, "node", "out")
	if err != nil || f.node != "evaluate" || f.out != "results" {
		t.Fatalf("got %+v %v", f, err)
	}
	f, err = parseProjectFlags("sail", nil, "node", "out")
	if err != nil || f.out != "out" {
		t.Fatalf("default out: %+v %v", f, err)
	}
	if _, err := parseProjectFlags("check", []string{"--force"}, "plugin"); err == nil {
		t.Fatal("check must reject --force")
	}
	if _, err := parseProjectFlags("push", []string{"--to"}, "to", "execute"); err == nil {
		t.Fatal("--to without value must fail")
	}
}

func TestCoreChecksWarnsAboutUncommittedSource(t *testing.T) {
	dir := newProjectRepo(t, true)
	_, fresh := testSpec(t, nil)
	os.WriteFile(filepath.Join(dir, "src", "a.py"), []byte("changed\n"), 0o644)
	findings := coreChecks(dir, fresh)
	var warned bool
	for _, f := range findings {
		if f.Where == "git" && f.Level == "WARN" && strings.Contains(f.Msg, "src/a.py") {
			warned = true
		}
	}
	if !warned {
		t.Fatalf("expected a warning about uncommitted src/a.py, got %+v", findings)
	}
}

func TestCachedBaseEnvUsesCache(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("XDG_CACHE_HOME", t.TempDir())
	os.WriteFile(filepath.Join(dir, "flake.nix"), []byte("{ }"), 0o644)
	os.WriteFile(filepath.Join(dir, "flake.lock"), []byte("{}"), 0o644)
	// Find the cache path by letting a first call fail to evaluate (no nix
	// needed: an empty result is not cached), then plant the cache file.
	if env := cachedBaseEnv("nix", dir); len(env) != 0 {
		t.Skip("nix evaluated something unexpectedly")
	}
	matches, _ := filepath.Glob(filepath.Join(cacheDir(), "base-env", "*"))
	if len(matches) != 0 {
		t.Fatalf("empty results must not be cached: %v", matches)
	}
	h := sha256.New()
	for _, name := range []string{"flake.nix", "flake.lock"} {
		data, _ := os.ReadFile(filepath.Join(dir, name))
		h.Write([]byte(name))
		h.Write(data)
	}
	cache := filepath.Join(cacheDir(), "base-env", hex.EncodeToString(h.Sum(nil))[:16]+".json")
	os.MkdirAll(filepath.Dir(cache), 0o755)
	os.WriteFile(cache, []byte(`{"LANG":"C.UTF-8"}`), 0o644)
	if env := cachedBaseEnv("nix", dir); env["LANG"] != "C.UTF-8" {
		t.Fatalf("cache not used: %v", env)
	}
	// Changing flake.lock changes the key: the stale cache is not used.
	os.WriteFile(filepath.Join(dir, "flake.lock"), []byte(`{"changed":true}`), 0o644)
	if env := cachedBaseEnv("nix", dir); env["LANG"] == "C.UTF-8" {
		t.Fatal("a cache for different flake.lock content must not be used")
	}
}

func TestRunlogDirPrecedence(t *testing.T) {
	state, root := t.TempDir(), t.TempDir()
	t.Setenv("XDG_STATE_HOME", state)
	t.Setenv("RF_RUNLOG_DIR", "")
	project := t.TempDir()
	ref := project + "#train"

	def := runlogDirFor(ref)
	if !strings.HasPrefix(def, filepath.Join(state, "reproflow", "runs")) || strings.HasPrefix(def, project) {
		t.Fatalf("default must be outside the project, under XDG_STATE_HOME: %s", def)
	}
	if runlogDirFor(project+"#other") != def {
		t.Fatal("all nodes of a project share one runlog directory")
	}
	if other := runlogDirFor(t.TempDir() + "#train"); other == def {
		t.Fatal("different projects must not share a runlog directory")
	}

	// Per project: runlog_dir in the spec (relative to the project).
	_, data := testSpec(t, func(d map[string]any) { d["runlog_dir"] = "runs" })
	os.WriteFile(filepath.Join(project, "reproflow.spec.json"), data, 0o644)
	if got := runlogDirFor(ref); got != filepath.Join(project, "runs") {
		t.Fatalf("spec runlog_dir: %s", got)
	}
	// Per user/machine: RF_RUNLOG_DIR wins.
	t.Setenv("RF_RUNLOG_DIR", root)
	if got := runlogDirFor(ref); !strings.HasPrefix(got, root) {
		t.Fatalf("RF_RUNLOG_DIR: %s", got)
	}
}
