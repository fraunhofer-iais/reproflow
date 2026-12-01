package cli

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

func i64(v int64) *int64 { return &v }

func TestMaskCredentials(t *testing.T) {
	env := map[string]string{
		"PATH": "/bin", "HOME": "/home/u", "OMP_NUM_THREADS": "1", "SSH_AUTH_SOCK_DIR": "/run",
		"CLAUDE_CODE_MESSAGING_TOKEN": "t", "AWS_SECRET_ACCESS_KEY": "s", "AWS_ACCESS_KEY_ID": "i",
		"DB_PASSWORD": "p", "GH_PAT": "g", "OPENAI_API_KEY": "k",
	}
	out, masked := maskCredentials(env)
	want := []string{"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "CLAUDE_CODE_MESSAGING_TOKEN", "DB_PASSWORD", "GH_PAT", "OPENAI_API_KEY"}
	if !reflect.DeepEqual(masked, want) {
		t.Fatalf("masked %v, want %v", masked, want)
	}
	for _, k := range want {
		if out[k] != MaskedValue {
			t.Errorf("%s not masked", k)
		}
	}
	if out["PATH"] != "/bin" || out["HOME"] != "/home/u" || len(out) != len(env) {
		t.Fatalf("everything else must be kept: %v", out)
	}
}

func TestMaskedEnvConfig(t *testing.T) {
	cfg := runlog.EnvConfig{Mode: "repro",
		EnvVars:       map[string]string{"OMP_NUM_THREADS": "8", "HF_TOKEN": "a"},
		EnvFileValues: map[string]string{"DB_PASSWORD": "b", "X": "1"}}
	m := maskedEnvConfig(cfg)
	if m.EnvVars["HF_TOKEN"] != MaskedValue || m.EnvFileValues["DB_PASSWORD"] != MaskedValue ||
		m.EnvVars["OMP_NUM_THREADS"] != "8" || m.EnvFileValues["X"] != "1" {
		t.Fatalf("masked: %+v", m)
	}
	if cfg.EnvVars["HF_TOKEN"] != "a" {
		t.Fatal("the config used for execution must keep the real value")
	}
}

func TestUnmaskFromShell(t *testing.T) {
	recorded := map[string]string{"A": "1", "HF_TOKEN": MaskedValue, "GH_PAT": MaskedValue}
	out, fromShell, missing := unmaskFromShell(recorded, map[string]string{"HF_TOKEN": "secret", "A": "changed"})
	if out["A"] != "1" || out["HF_TOKEN"] != "secret" {
		t.Fatalf("recorded values win, masked ones come from the shell: %v", out)
	}
	if _, ok := out["GH_PAT"]; ok || !reflect.DeepEqual(missing, []string{"GH_PAT"}) || !reflect.DeepEqual(fromShell, []string{"HF_TOKEN"}) {
		t.Fatalf("fromShell=%v missing=%v out=%v", fromShell, missing, out)
	}
}

func TestRecordedHostEnv(t *testing.T) {
	env := map[string]string{"PATH": "/bin", "MY_TOKEN": "x"}
	if rec, _ := recordedHostEnv("repro", env); rec != nil {
		t.Fatalf("repro mode records no host env, got %v", rec)
	}
	rec, masked := recordedHostEnv("inherit", env)
	if rec["PATH"] != "/bin" || rec["MY_TOKEN"] != MaskedValue || !reflect.DeepEqual(masked, []string{"MY_TOKEN"}) {
		t.Fatalf("inherit mode records everything, masked: %v %v", rec, masked)
	}
}

func TestReadEnvFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "dev.env")
	os.WriteFile(path, []byte("# comment\n\nOMP_NUM_THREADS=8\nexport A=\"quoted\"\nB='single'\nC=a=b\n"), 0o644)
	got, err := readEnvFile(path)
	want := map[string]string{"OMP_NUM_THREADS": "8", "A": "quoted", "B": "single", "C": "a=b"}
	if err != nil || !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v %v", got, err)
	}
	os.WriteFile(path, []byte("not an assignment\n"), 0o644)
	if _, err := readEnvFile(path); err == nil || !strings.Contains(err.Error(), ":1:") {
		t.Fatalf("expected a line-numbered error, got %v", err)
	}
}

func TestReproducibilityLabel(t *testing.T) {
	cases := []struct {
		mode      string
		overrides map[string]string
		want      string
	}{
		{"repro", nil, "baseline"},
		{"repro", map[string]string{"A": "1"}, "overridden"},
		{"inherit", nil, "inherited_host_env"},
		{"inherit", map[string]string{"A": "1"}, "inherited_host_env"},
	}
	for _, c := range cases {
		if got := reproducibilityLabel(c.mode, c.overrides); got != c.want {
			t.Errorf("%s %v: got %s want %s", c.mode, c.overrides, got, c.want)
		}
	}
}

func TestResolveSeedEnvBinding(t *testing.T) {
	b := spec.SeedBinding{Env: "RF_SEED", Default: i64(0)}

	env := map[string]string{}
	_, info, err := resolveSeed(b, i64(7), env, nil, "repro", nil)
	if err != nil || env["RF_SEED"] != "7" || *info.Value != 7 || info.Source != "reproflow --seed" {
		t.Fatalf("--seed: env=%v info=%+v err=%v", env, info, err)
	}

	_, info, _ = resolveSeed(b, nil, map[string]string{"RF_SEED": "4"}, nil, "repro", nil)
	if *info.Value != 4 || info.Source != "--env" {
		t.Fatalf("--env: %+v", info)
	}

	host := map[string]string{"RF_SEED": "5"}
	_, info, _ = resolveSeed(b, nil, map[string]string{}, host, "repro", nil)
	if *info.Value != 0 || info.Source != "spec default" {
		t.Fatalf("repro mode must ignore host env: %+v", info)
	}
	_, info, _ = resolveSeed(b, nil, map[string]string{}, host, "inherit", nil)
	if *info.Value != 5 || info.Source != "host env" {
		t.Fatalf("inherit mode must see host env: %+v", info)
	}

	if _, _, err := resolveSeed(b, i64(1), map[string]string{"RF_SEED": "2"}, nil, "repro", nil); err == nil {
		t.Fatal("--seed conflicting with --env must fail")
	}

	_, info, _ = resolveSeed(spec.SeedBinding{Env: "S"}, nil, map[string]string{"S": "abc"}, nil, "repro", nil)
	if info.Value != nil || info.Raw != "abc" {
		t.Fatalf("non-integer seed must be kept raw: %+v", info)
	}
	_, info, _ = resolveSeed(spec.SeedBinding{Env: "S"}, nil, map[string]string{}, nil, "repro", nil)
	if info.Source != "unset" || info.Value != nil {
		t.Fatalf("unset: %+v", info)
	}
}

func TestResolveSeedArgBinding(t *testing.T) {
	b := spec.SeedBinding{Arg: "--seed", Default: i64(0)}

	args, info, err := resolveSeed(b, i64(3), map[string]string{}, nil, "repro", []string{"--epochs", "2"})
	if err != nil || !reflect.DeepEqual(args, []string{"--epochs", "2", "--seed", "3"}) || *info.Value != 3 {
		t.Fatalf("--seed appends the flag: args=%v info=%+v err=%v", args, info, err)
	}

	for _, given := range [][]string{{"--seed", "9"}, {"--seed=9"}} {
		_, info, _ := resolveSeed(b, nil, map[string]string{}, nil, "repro", given)
		if *info.Value != 9 || info.Source != "app arguments" {
			t.Fatalf("%v: %+v", given, info)
		}
	}

	if _, _, err := resolveSeed(b, i64(1), map[string]string{}, nil, "repro", []string{"--seed", "2"}); err == nil {
		t.Fatal("--seed together with the flag in the app args must fail")
	}

	_, info, _ = resolveSeed(b, nil, map[string]string{}, nil, "repro", nil)
	if *info.Value != 0 || info.Source != "spec default" {
		t.Fatalf("default: %+v", info)
	}
}

func TestRuntimeReportPath(t *testing.T) {
	if got := runtimeReportPath("/x/runs/20261026T1-1.runlog.json"); got != "/x/runs/20261026T1-1.runtime.json" {
		t.Fatalf("got %s", got)
	}
}

func TestCollectRuntimeReport(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "r.runtime.json")
	seed := &runlog.SeedInfo{Binding: "arg:--seed", Value: i64(1), Source: "app arguments"}

	if r := collectRuntimeReport(path, seed, true); r.Status != "not_applied" || len(r.Warnings) != 1 {
		t.Fatalf("missing but expected report: %+v", r)
	}
	if r := collectRuntimeReport(path, seed, false); r.Status != "none" || len(r.Warnings) != 0 {
		t.Fatalf("missing and not expected (no profile or no addon) must stay silent: %+v", r)
	}

	os.WriteFile(path, []byte(`{"addon": {"name": "reproflow/runtime"}, "seed": {"value": 1}}`), 0o644)
	if r := collectRuntimeReport(path, seed, true); r.Status != "applied" || len(r.Warnings) != 0 || len(r.Report) == 0 {
		t.Fatalf("matching report: %+v", r)
	}

	os.WriteFile(path, []byte(`{"seed": {"value": 2}}`), 0o644)
	if r := collectRuntimeReport(path, seed, true); len(r.Warnings) != 1 || !strings.Contains(r.Warnings[0], "applied seed 2") {
		t.Fatalf("seed mismatch must be reported: %+v", r)
	}

	os.WriteFile(path, []byte(`not json`), 0o644)
	if r := collectRuntimeReport(path, seed, true); r.Status != "invalid" {
		t.Fatalf("invalid report: %+v", r)
	}
}

func TestCredentialFingerprints(t *testing.T) {
	salt := newCredentialSalt()
	rec := credentialFingerprints(map[string]string{"OPENAI_API_KEY": "sk-one", "SEED": "3"}, salt)
	if len(rec) != 1 || !strings.HasPrefix(rec["OPENAI_API_KEY"], "pbkdf2-sha256:") || strings.Contains(rec["OPENAI_API_KEY"], "sk-one") {
		t.Fatalf("unexpected %v", rec)
	}
	if w := compareCredentials(map[string]string{"OPENAI_API_KEY": "sk-one"}, salt, rec); len(w) != 0 {
		t.Fatalf("same key: %v", w)
	}
	if w := compareCredentials(map[string]string{"OPENAI_API_KEY": "sk-two"}, salt, rec); len(w) != 1 {
		t.Fatalf("other key: %v", w)
	}
	if w := compareCredentials(map[string]string{}, salt, rec); len(w) != 1 {
		t.Fatalf("missing key: %v", w)
	}
	if other := credentialFingerprints(map[string]string{"OPENAI_API_KEY": "sk-one"}, newCredentialSalt()); other["OPENAI_API_KEY"] == rec["OPENAI_API_KEY"] {
		t.Fatal("fingerprints must depend on the runlog's salt")
	}
}
