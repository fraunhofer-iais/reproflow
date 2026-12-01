package plugin

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// fakePlugin writes a shell script implementing the plugin contract.
// claims controls whether `detect` succeeds.
func fakePlugin(t *testing.T, dir, name string, claims bool) *Plugin {
	t.Helper()
	detect := "exit 1"
	if claims {
		detect = "exit 0"
	}
	script := `#!/bin/sh
case "$1" in
  info)    echo '{"name": "` + name + `", "language": "fake", "version": "0"}' ;;
  detect)  ` + detect + ` ;;
  check)   echo '{"plugin": {"name": "` + name + `", "language": "fake"}, "findings": [{"level": "OK", "where": "x", "msg": "fine"}]}' ;;
  compile) if [ "$3" = "--dry-run" ]; then echo '{"schema_version": "reproflow.spec/0.1"}'; else echo "progress" >&2; echo '{"wrote": ["reproflow.spec.json"], "spec_digest": "d"}'; fi ;;
  *)       echo "unknown $1" >&2; exit 2 ;;
esac
`
	path := filepath.Join(dir, name+".sh")
	if err := os.WriteFile(path, []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	return New("sh " + path)
}

func TestSelectSingleClaim(t *testing.T) {
	dir := t.TempDir()
	plugins := []*Plugin{fakePlugin(t, dir, "rf-r", false), fakePlugin(t, dir, "rf-py", true)}
	p, err := Select(plugins, dir, "", "")
	if err != nil {
		t.Fatal(err)
	}
	if p.Info.Name != "rf-py" || p.Info.Language != "fake" {
		t.Fatalf("selected %+v", p.Info)
	}
}

func TestSelectAmbiguousNeedsPinOrFlag(t *testing.T) {
	dir := t.TempDir()
	plugins := []*Plugin{fakePlugin(t, dir, "rf-py", true), fakePlugin(t, dir, "rf-r", true)}

	if _, err := Select(plugins, dir, "", ""); err == nil || !strings.Contains(err.Error(), "--plugin") {
		t.Fatalf("expected an ambiguity error, got %v", err)
	}
	p, err := Select(plugins, dir, "", "rf-r")
	if err != nil || p.Info.Name != "rf-r" {
		t.Fatalf("pin should resolve the tie, got %v %v", p, err)
	}
	p, err = Select(plugins, dir, "rf-py", "rf-r")
	if err != nil || p.Info.Name != "rf-py" {
		t.Fatalf("explicit flag should win over the pin, got %v %v", p, err)
	}
}

func TestSelectErrors(t *testing.T) {
	dir := t.TempDir()
	if _, err := Select(nil, dir, "", ""); err == nil || !strings.Contains(err.Error(), EnvVar) {
		t.Fatalf("expected a configuration hint, got %v", err)
	}
	plugins := []*Plugin{fakePlugin(t, dir, "rf-py", false)}
	if _, err := Select(plugins, dir, "", ""); err == nil || !strings.Contains(err.Error(), "no language plugin") {
		t.Fatalf("expected no-plugin error, got %v", err)
	}
	plugins = []*Plugin{fakePlugin(t, dir, "rf-py", true)}
	if _, err := Select(plugins, dir, "", "rf-r"); err == nil || !strings.Contains(err.Error(), `"rf-r"`) {
		t.Fatalf("a pin to an unavailable plugin must be reported, got %v", err)
	}
}

func TestContractCalls(t *testing.T) {
	dir := t.TempDir()
	p := fakePlugin(t, dir, "rf-py", true)
	res, err := p.Check(dir)
	if err != nil || len(res.Findings) != 1 || res.Plugin.Name != "rf-py" {
		t.Fatalf("check: %+v %v", res, err)
	}
	spec, err := p.DryRun(dir)
	if err != nil || !strings.Contains(string(spec), "reproflow.spec/0.1") {
		t.Fatalf("dry run: %s %v", spec, err)
	}
	out, err := p.Compile(dir)
	if err != nil || out.SpecDigest != "d" {
		t.Fatalf("compile: %+v %v", out, err)
	}
}

func TestConfiguredFromEnv(t *testing.T) {
	t.Setenv(EnvVar, "python3 /a/rfpy.py ; rf-r plugin")
	ps := Configured()
	if len(ps) != 2 || ps[0].argv[1] != "/a/rfpy.py" || ps[1].Command != "rf-r plugin" {
		t.Fatalf("parsed %+v", ps)
	}
}

func TestConfiguredFromPath(t *testing.T) {
	t.Setenv(EnvVar, "")
	a, b := t.TempDir(), t.TempDir()
	for dir, names := range map[string][]string{a: {"reproflow-plugin-python", "reproflow-plugin-x"}, b: {"reproflow-plugin-python"}} {
		for _, n := range names {
			if err := os.WriteFile(filepath.Join(dir, n), []byte("#!/bin/sh\n"), 0o755); err != nil {
				t.Fatal(err)
			}
		}
	}
	if err := os.WriteFile(filepath.Join(b, "reproflow-plugin-noexec"), nil, 0o644); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", a+string(os.PathListSeparator)+b)
	ps := Configured()
	if len(ps) != 2 || ps[0].Command != filepath.Join(a, "reproflow-plugin-python") || ps[1].Command != filepath.Join(a, "reproflow-plugin-x") {
		t.Fatalf("found %+v", ps)
	}
}

func TestSelectShowsWhyAPluginDeclined(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "decliner.sh")
	script := `#!/bin/sh
case "$1" in
  info)   echo '{"name": "rf-py", "language": "python", "version": "0", "init": "rfpy init"}' ;;
  detect) echo "pyproject.toml is not valid TOML: Cannot overwrite a value (at line 15)" >&2; exit 1 ;;
esac
`
	if err := os.WriteFile(path, []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
	_, err := Select([]*Plugin{New("sh " + path)}, dir, "", "")
	if err == nil || !strings.Contains(err.Error(), "it declined: pyproject.toml is not valid TOML") {
		t.Fatalf("expected the plugin's reason, got %v", err)
	}
}
