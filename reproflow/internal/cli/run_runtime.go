package cli

// Run-time provenance helpers: host env recording with credential masking,
// env files, seed binding, and the in-process runtime report written by the
// (project-owned) runtime addon.

import (
	"bufio"
	"crypto/pbkdf2"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"

	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

// RuntimeReportEnv tells the app where to write its in-process runtime report.
const RuntimeReportEnv = "RF_RUNTIME_REPORT"

// MaskedValue replaces the value of credential-like variables in runlogs.
const MaskedValue = "<masked>"

// ReplayPlaceholder stands in for a credential on a replay that answers from a
// recording (the real value is neither recorded nor needed).
const ReplayPlaceholder = "reproflow-replay-placeholder"

var (
	credentialFragments = []string{"TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "API_KEY", "APIKEY", "PRIVATE"}
	credentialSuffixes  = []string{"_KEY", "_KEY_ID", "_PAT"}
	envKeyPattern       = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`)
)

// isCredentialName reports whether a variable name looks like it holds a credential.
func isCredentialName(name string) bool {
	upper := strings.ToUpper(name)
	for _, f := range credentialFragments {
		if strings.Contains(upper, f) {
			return true
		}
	}
	for _, s := range credentialSuffixes {
		if strings.HasSuffix(upper, s) {
			return true
		}
	}
	return false
}

// maskCredentials returns a copy of env with credential-like values masked,
// plus the sorted names that were masked.
func maskCredentials(env map[string]string) (map[string]string, []string) {
	out := make(map[string]string, len(env))
	var masked []string
	for k, v := range env {
		if isCredentialName(k) {
			out[k] = MaskedValue
			masked = append(masked, k)
		} else {
			out[k] = v
		}
	}
	sort.Strings(masked)
	return out, masked
}

func maskedEnv(env map[string]string) map[string]string {
	if env == nil {
		return nil
	}
	out, _ := maskCredentials(env)
	return out
}

// maskedEnvConfig is the env config as written to a runlog.
func maskedEnvConfig(cfg runlog.EnvConfig) runlog.EnvConfig {
	cfg.EnvVars = maskedEnv(cfg.EnvVars)
	cfg.EnvFileValues = maskedEnv(cfg.EnvFileValues)
	return cfg
}

// unmaskFromShell fills masked values from the current shell. It returns the
// names taken from the shell and the names that stay unset.
func unmaskFromShell(recorded, shell map[string]string) (map[string]string, []string, []string) {
	out := make(map[string]string, len(recorded))
	var fromShell, missing []string
	for k, v := range recorded {
		if v != MaskedValue {
			out[k] = v
			continue
		}
		if sv, ok := shell[k]; ok {
			out[k] = sv
			fromShell = append(fromShell, k)
		} else {
			missing = append(missing, k)
		}
	}
	sort.Strings(fromShell)
	sort.Strings(missing)
	return out, fromShell, missing
}

// readEnvFile parses KEY=VALUE lines ("export " prefix, quotes and # comments allowed).
func readEnvFile(path string) (map[string]string, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	values := map[string]string{}
	scanner := bufio.NewScanner(f)
	for line := 1; scanner.Scan(); line++ {
		text := strings.TrimSpace(scanner.Text())
		if text == "" || strings.HasPrefix(text, "#") {
			continue
		}
		text = strings.TrimPrefix(text, "export ")
		key, value, ok := strings.Cut(text, "=")
		key = strings.TrimSpace(key)
		if !ok || !envKeyPattern.MatchString(key) {
			return nil, fmt.Errorf("%s:%d: expected KEY=VALUE, got %q", path, line, scanner.Text())
		}
		value = strings.TrimSpace(value)
		if len(value) >= 2 && (value[0] == '"' || value[0] == '\'') && value[len(value)-1] == value[0] {
			value = value[1 : len(value)-1]
		}
		values[key] = value
	}
	return values, scanner.Err()
}

// reproducibilityLabel classifies a run for the runlog.
func reproducibilityLabel(envMode string, overrides map[string]string) string {
	switch {
	case envMode == "inherit":
		return "inherited_host_env"
	case len(overrides) > 0:
		return "overridden"
	default:
		return "baseline"
	}
}

// recordedHostEnv is what a runlog stores about the host env: nothing in repro
// mode (the node never sees it), everything with credentials masked in inherit mode.
func recordedHostEnv(envMode string, hostEnv map[string]string) (map[string]string, []string) {
	if envMode != "inherit" {
		return nil, nil
	}
	return maskCredentials(hostEnv)
}

// findArgValue returns the value of `--flag V` or `--flag=V` in args.
func findArgValue(args []string, flag string) (string, bool) {
	for i, a := range args {
		if a == flag && i+1 < len(args) {
			return args[i+1], true
		}
		if v, ok := strings.CutPrefix(a, flag+"="); ok {
			return v, true
		}
	}
	return "", false
}

// resolveSeed applies `reproflow run --seed N` through the node's binding and
// determines the effective seed. envVars (the --env overrides) is updated in
// place; the returned args are the app arguments to use.
func resolveSeed(b spec.SeedBinding, seedFlag *int64, envVars, hostEnv map[string]string, envMode string, appArgs []string) ([]string, *runlog.SeedInfo, error) {
	info := &runlog.SeedInfo{Binding: b.Describe()}
	raw, source := "", ""

	if b.Arg != "" {
		existing, present := findArgValue(appArgs, b.Arg)
		switch {
		case seedFlag != nil && present:
			return nil, nil, fmt.Errorf("--seed conflicts with %s %s already in the app arguments", b.Arg, existing)
		case seedFlag != nil:
			appArgs = append(append([]string{}, appArgs...), b.Arg, strconv.FormatInt(*seedFlag, 10))
			raw, source = strconv.FormatInt(*seedFlag, 10), "reproflow --seed"
		case present:
			raw, source = existing, "app arguments"
		}
	} else {
		existing, present := envVars[b.Env]
		switch {
		case seedFlag != nil && present && existing != strconv.FormatInt(*seedFlag, 10):
			return nil, nil, fmt.Errorf("--seed %d conflicts with --env %s=%s", *seedFlag, b.Env, existing)
		case seedFlag != nil:
			envVars[b.Env] = strconv.FormatInt(*seedFlag, 10)
			raw, source = envVars[b.Env], "reproflow --seed"
		case present:
			raw, source = existing, "--env"
		case envMode == "inherit" && hostEnv[b.Env] != "":
			// In repro mode the wrapper starts from an empty env, so only inherit mode sees host vars.
			raw, source = hostEnv[b.Env], "host env"
		}
	}

	switch {
	case source == "" && b.Default != nil:
		v := *b.Default
		info.Value, info.Source = &v, "spec default"
	case source == "":
		info.Source = "unset"
	default:
		info.Source = source
		if v, err := strconv.ParseInt(raw, 10, 64); err == nil {
			info.Value = &v
		} else {
			info.Raw = raw
		}
	}
	return appArgs, info, nil
}

// runtimeReportPath places the report next to the runlog.
func runtimeReportPath(runlogPath string) string {
	base := strings.TrimSuffix(strings.TrimSuffix(runlogPath, ".json"), ".runlog")
	return base + ".runtime.json"
}

// resolveRunlogAndReport resolves the runlog path up front (the report sits
// next to it) and removes a stale report. The report path is handed to the
// process only; it is never recorded in runtime_env, so it does not change the
// run's environment identity.
func resolveRunlogAndReport(flakeRef string, runlogOut *string, noRunlog bool) (string, error) {
	if noRunlog {
		return "", nil
	}
	if *runlogOut == "" {
		p, err := defaultRunLogPath(flakeRef)
		if err != nil {
			return "", fmt.Errorf("failed to determine runlog path: %w", err)
		}
		*runlogOut = p
	}
	abs, err := filepath.Abs(*runlogOut)
	if err != nil {
		return "", err
	}
	*runlogOut = abs
	// Create the directory before the run: the app writes its report there,
	// and a run must never end up without its runlog.
	if err := os.MkdirAll(filepath.Dir(abs), 0o755); err != nil {
		return "", fmt.Errorf("cannot create runlog directory: %w", err)
	}
	reportPath := runtimeReportPath(abs)
	_ = os.Remove(reportPath)
	return reportPath, nil
}

// prepareLegacyRuntimeReport: for nodes not compiled with `reproflow compile`,
// the executor still assembles the env (RF_RUNTIME_ENV), now with the report path.
func prepareLegacyRuntimeReport(flakeRef string, runlogOut *string, noRunlog bool, runtimeEnv map[string]string, cfg runlog.EnvConfig) (string, error) {
	reportPath, err := resolveRunlogAndReport(flakeRef, runlogOut, noRunlog)
	if err != nil || reportPath == "" {
		return reportPath, err
	}
	applyRuntimeInvocationToProcess(mergeEnv(runtimeEnv, map[string]string{RuntimeReportEnv: reportPath}), cfg)
	return reportPath, nil
}

func logRuntimeReport(r *runlog.RuntimeReport) {
	if r == nil || r.Status == "none" {
		return
	}
	logf("In-process runtime report: %s", r.Status)
	for _, w := range r.Warnings {
		logf("WARNING: %s", w)
	}
}

// collectRuntimeReport reads the report the app wrote (if any) and checks it
// against the seed reproflow resolved. A missing report is only a problem if
// one was expected (profile with in-process actions + runtime addon registered).
func collectRuntimeReport(path string, seed *runlog.SeedInfo, expected bool) *runlog.RuntimeReport {
	data, err := os.ReadFile(path)
	if err != nil && !expected {
		return &runlog.RuntimeReport{Status: "none"}
	}
	if err != nil {
		return &runlog.RuntimeReport{
			Status:   "not_applied",
			Warnings: []string{"no in-process runtime report: the node did not apply its profile in-process (or exited before it)"},
		}
	}
	rep := &runlog.RuntimeReport{Status: "applied", Path: path}
	var parsed struct {
		Seed struct {
			Value *int64 `json:"value"`
		} `json:"seed"`
		// What the in-process runtime couldn't do (an unknown level, a framework
		// without a deterministic mode): shown as warnings, not only recorded.
		Caveats []string `json:"caveats"`
	}
	if err := json.Unmarshal(data, &parsed); err != nil {
		rep.Status = "invalid"
		rep.Warnings = append(rep.Warnings, "runtime report is not valid JSON: "+err.Error())
		return rep
	}
	rep.Report = json.RawMessage(data)
	for _, c := range parsed.Caveats {
		rep.Warnings = append(rep.Warnings, "in-process profile: "+c)
	}
	if seed != nil && seed.Value != nil && parsed.Seed.Value != nil && *seed.Value != *parsed.Seed.Value {
		rep.Warnings = append(rep.Warnings, fmt.Sprintf("the app applied seed %d, but reproflow resolved seed %d (%s)", *parsed.Seed.Value, *seed.Value, seed.Source))
	}
	return rep
}

// Credentials: runlogs mask their values, but keep a salted, slow fingerprint
// of each, so a replay can tell whether it got the same value (from the shell)
// without the runlog revealing it. 100k PBKDF2 rounds and 64 bits make
// guessing weak values expensive; real tokens can't be guessed anyway.
const credentialRounds = 100_000

func newCredentialSalt() string {
	b := make([]byte, 16)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}

// credentialFingerprints fingerprints the credential-like values of env.
func credentialFingerprints(env map[string]string, salt string) map[string]string {
	var out map[string]string
	for k, v := range env {
		if !isCredentialName(k) || v == "" || v == MaskedValue || v == ReplayPlaceholder {
			continue
		}
		key, err := pbkdf2.Key(sha256.New, v, []byte(salt+":"+k), credentialRounds, 8)
		if err != nil {
			continue
		}
		if out == nil {
			out = map[string]string{}
		}
		out[k] = "pbkdf2-sha256:" + hex.EncodeToString(key)
	}
	return out
}

// compareCredentials checks the replay's credentials against the recorded run's.
func compareCredentials(env map[string]string, salt string, recorded map[string]string) []string {
	if salt == "" || len(recorded) == 0 {
		return nil
	}
	now := credentialFingerprints(env, salt)
	var warnings []string
	for _, k := range sortedStringKeys(recorded) {
		switch got, ok := now[k]; {
		case !ok:
			warnings = append(warnings, fmt.Sprintf("%s: the replayed run had a value, this replay has none", k))
		case got != recorded[k]:
			warnings = append(warnings, fmt.Sprintf("%s is not the value the replayed run used (another key or account)", k))
		default:
			logf("Credential %s: the same value as the replayed run (checked by fingerprint)", k)
		}
	}
	return warnings
}
