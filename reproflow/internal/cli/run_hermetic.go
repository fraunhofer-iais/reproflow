package cli

// Hermetic runs of compiled nodes.
//
// A compiled node (reproflow.spec.json + a flake.nix generated from it)
// assembles its own environment: its wrapper bakes the node env and bridges
// host facts it declares (e.g. a GPU driver). reproflow only
//   - passes declared options (seed) and explicit overrides through RF_ENV_FILE,
//     which the node's wrapper merges itself,
//   - records everything needed to replay the run.
// It never computes or replaces the env the node runs with.

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"reproflow/internal/artifacts"
	"reproflow/internal/netrec"
	"reproflow/internal/nix"
	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

type compiledTarget struct {
	Dir   string
	Spec  *spec.Spec
	Node  string
	Stale bool // flake.nix was generated from a different spec
}

// loadCompiledTarget returns the compiled node a flake ref points to, or nil
// for anything else (those keep the legacy, executor-assembled env).
func loadCompiledTarget(flakeRef string) *compiledTarget {
	dir := detectLocalFlakePath(flakeRef)
	if dir == "" {
		return nil
	}
	data, err := os.ReadFile(dir + "/flake.nix")
	if err != nil {
		return nil
	}
	digest, generated := spec.FlakeDigest(string(data))
	if !generated {
		return nil
	}
	s, err := spec.Load(dir)
	if err != nil {
		return nil
	}
	node := s.DefaultNode
	if idx := strings.IndexRune(flakeRef, '#'); idx >= 0 && flakeRef[idx+1:] != "" {
		node = flakeRef[idx+1:]
	}
	if _, ok := s.Nodes[node]; !ok {
		return nil
	}
	return &compiledTarget{Dir: dir, Spec: s, Node: node, Stale: digest != s.SpecDigest}
}

// compiledRun is everything a hermetic run needs; reruns fill it from a runlog.
type compiledRun struct {
	envMode         string            // repro | inherit
	overrides       map[string]string // --env (and recorded overrides on rerun)
	envFile         string            // --env-file path (new runs)
	envFileValues   map[string]string // recorded env file values (reruns)
	envFileHash     string            // recorded (reruns)
	envFileRecorded string            // recorded path (reruns)
	seedFlag        *int64
	seed            *runlog.SeedInfo  // recorded seed (reruns)
	hostEnv         map[string]string // env the node may inherit (inherit mode)
	hostFromShell   []string          // masked host vars filled from the rerun shell
	replayHostEnv   bool              // run nix with hostEnv instead of the current env
	runlogOut       string
	noRunlog        bool
	appArgs         []string
	localSourceMode string
	rerunOf         string
	rerunArtifacts  map[string]runlog.ArtifactRecord // fingerprints of the replayed run
	coldCache       bool                             // --cold: an empty, temporary node cache
	restoreState    bool                             // --restore-state (replays)
	allowStale      bool                             // --allow-stale: run although authored inputs changed
	netFlag         string                           // --net
	rerunNetwork    *runlog.Network                  // the replayed run's traffic
	outputsTo       string                           // --outputs-to (replays)
	rerunCredSalt   string                           // the replayed run's credential fingerprints
	rerunCreds      map[string]string
	svc             serviceFlags                  // services the node uses (--service ...)
	rerunServices   map[string]*runlog.ServiceUse // the replayed run's services
	serve           *serveConfig                  // `reproflow serve`: the node is a service
}

func runCompiled(opts GlobalOptions, ct *compiledTarget, flakeRef string, p compiledRun) error {
	node := ct.Spec.Nodes[ct.Node]
	var warnings []string
	if ct.Stale {
		warnings = append(warnings, "flake.nix was generated from an older reproflow.spec.json; run `reproflow compile`")
	}
	// The authored inputs the spec was compiled from (pyproject.toml, the lock, …): changed since,
	// the node would run the old configuration and environment.
	// Nix builds from the git tree: a file under the source roots that git doesn't track isn't
	// in the build, so code that imports it fails (or runs an older version).
	if untracked := untrackedSources(ct.Dir, ct.Spec.Source.Roots); len(untracked) > 0 && p.rerunOf == "" {
		msg := strings.Join(untracked, ", ") + " not tracked by git: Nix builds from the git tree, so the run " +
			"doesn't see it"
		if !p.allowStale {
			return fmt.Errorf("%s. `git add` it (or `--allow-stale` to run without it, recorded)", msg)
		}
		warnings = append(warnings, msg+" (--allow-stale)")
	}
	if changed := staleInputs(ct.Dir, ct.Spec); len(changed) > 0 && p.rerunOf == "" {
		msg := strings.Join(changed, ", ") + " changed since `reproflow compile`: the node would run the configuration " +
			"and environment compiled before"
		if !p.allowStale {
			return fmt.Errorf("%s. Run `reproflow compile` (or `--allow-stale` to run the compiled state anyway, recorded)", msg)
		}
		warnings = append(warnings, msg+" (--allow-stale)")
	}

	// Overrides: env file first, --env wins.
	fileValues := p.envFileValues
	fileHash := p.envFileHash
	if p.envFile != "" {
		v, err := readEnvFile(p.envFile)
		if err != nil {
			return fmt.Errorf("--env-file: %w", err)
		}
		h, err := hashFile(p.envFile)
		if err != nil {
			return err
		}
		fileValues, fileHash = v, h
	}
	overrides := mergeEnv(fileValues, p.overrides)

	// Declared options: the seed goes through the node's binding.
	options := map[string]string{}
	var seedInfo *runlog.SeedInfo
	args := p.appArgs
	if node.Seed != nil {
		if name := node.Seed.Env; name != "" {
			if v, ok := overrides[name]; ok { // setting the seed variable is the option, not an override
				options[name] = v
				delete(overrides, name)
			}
		}
		if p.seed != nil {
			seedInfo = p.seed
			if name := node.Seed.Env; name != "" && seedInfo.Value != nil &&
				(seedInfo.Source == "reproflow --seed" || seedInfo.Source == "--env") {
				options[name] = fmt.Sprint(*seedInfo.Value)
			}
		} else {
			var err error
			args, seedInfo, err = resolveSeed(*node.Seed, p.seedFlag, options, p.hostEnv, p.envMode, args)
			if err != nil {
				return err
			}
		}
		logf("Seed for node %s: %s (%s)", ct.Node, seedDisplay(seedInfo), seedInfo.Binding)
	} else if p.seedFlag != nil {
		return fmt.Errorf("--seed: node %q declares no seed binding; add `seed = { arg = \"--seed\" }` (or `{ env = \"RF_SEED\" }`) to [tool.reproflow.nodes.%s] if it uses one", ct.Node, ct.Node)
	}

	// Env options the node declares are run-time choices, not overrides. They
	// stay in env_config (that is what a rerun replays) but don't change the label.
	declared := map[string]string{}
	for k, v := range overrides {
		if node.IsEnvOption(k) {
			declared[k] = v
			options[k] = v
			delete(overrides, k)
		}
	}

	if p.outputsTo != "" {
		if p.rerunArtifacts == nil {
			return fmt.Errorf("--outputs-to is for replays: reproflow run RUNLOG --outputs-to DIR")
		}
		var moved []string
		var err error
		if args, options, moved, err = redirectOutputs(node, args, options, p.outputsTo, mustGetwd()); err != nil {
			return err
		}
		logf("Replay: outputs go under %s", p.outputsTo)
		warnings = append(warnings, moved...)
	}
	parameters, err := checkCall(ct.Node, node.Interface, args, envLookup(mergeEnv(options, overrides), node.Env))
	if err != nil {
		return err
	}

	verbatim := wrapperTakesVerbatimValues(ct.Dir)
	for k, v := range mergeEnv(options, overrides) {
		if strings.ContainsAny(v, "\n\r\x00") {
			return fmt.Errorf("value of %s contains a line break or NUL, which no env channel carries", k)
		}
		if !verbatim && strings.ContainsAny(v, " \t") {
			return fmt.Errorf("value of %s contains whitespace, which this flake's node wrapper can't pass on; "+
				"`reproflow compile` regenerates it with a wrapper that passes values verbatim", k)
		}
	}
	var overrideWarnings []string
	for _, k := range sortedStringKeys(overrides) {
		if v, ok := node.Env[k]; ok && v != overrides[k] {
			src := "the node"
			if node.Profile != nil {
				if _, inProfile := node.Profile.Env[k]; inProfile {
					src = "profile " + node.Profile.Name
				}
			}
			overrideWarnings = append(overrideWarnings, fmt.Sprintf("%s=%s overrides %s=%s set by %s", k, overrides[k], k, v, src))
		}
	}
	for _, w := range overrideWarnings {
		logf("WARNING: %s", w)
	}

	// What the node will run with (recorded, not applied): its base env and
	// baked node env, then declared options, then overrides.
	// Credential-like values are masked: replay takes overrides from env_config, not from here.
	baseEnv := cachedBaseEnv(nix.Mode(opts.Mode), ct.Dir)

	// Credentials the node gets: fingerprinted (masked in the runlog), and on a
	// replay compared with the replayed run's.
	credEnv := mergeEnv(mergeEnv(fileValues, overrides), options)
	if p.envMode == "inherit" {
		credEnv = mergeEnv(p.hostEnv, credEnv)
	}
	compared := p.rerunCreds
	// A replay that answers from a recording never reaches the real service: a credential the
	// replayed run had and this shell lacks gets a placeholder, so clients that insist on a key
	// start (runlogs never contain the real value).
	if mode, _, err := netMode(p.netFlag, node, p.rerunNetwork); err == nil && mode == netrec.Replay {
		compared = map[string]string{}
		for _, k := range sortedStringKeys(p.rerunCreds) {
			if v, ok := credEnv[k]; ok && v != "" {
				compared[k] = p.rerunCreds[k]
				continue
			}
			if options == nil {
				options = map[string]string{}
			}
			options[k], credEnv[k] = ReplayPlaceholder, ReplayPlaceholder
			logf("Credential %s: not set here; the replay answers from the recording, so it gets a placeholder", k)
		}
	}
	warnings = append(warnings, compareCredentials(credEnv, p.rerunCredSalt, compared)...)
	credSalt := newCredentialSalt()
	credFingerprints := credentialFingerprints(credEnv, credSalt)
	if credFingerprints == nil {
		credSalt = ""
	}
	effectiveEnv, _ := maskCredentials(mergeEnv(mergeEnv(mergeEnv(baseEnv, node.Env), options), overrides))

	reportPath, err := resolveRunlogAndReport(flakeRef, &p.runlogOut, p.noRunlog)
	if err != nil {
		return err
	}
	// The plugin states whether the node writes an in-process report (its
	// profile has in-process actions and the node can perform them).
	reportExpected := node.ExpectsReport()

	// Process env for `nix run`: the current shell, or the replayed host env of
	// an inherit-mode run. The node reads only RF_ENV_MODE and RF_ENV_FILE from us.
	if p.replayHostEnv {
		setProcessEnv(p.hostEnv)
	}
	channel := mergeEnv(options, overrides)
	if reportPath != "" {
		channel[RuntimeReportEnv] = reportPath
	}
	// A service node (`reproflow serve`): its port, chosen by the core.
	var serveSess *serveSession
	if p.serve != nil {
		if serveSess, err = newServeSession(*p.serve, ct.Dir, ct.Node, node); err != nil {
			return err
		}
		for k, v := range serveSess.env() {
			channel[k] = v
		}
	}
	// Services the node uses: endpoints, identities, recorders.
	svcUses, svcEnv, svcWarnings, err := startServiceUses(ct, node, p.svc, p.rerunServices, p.netFlag, p.runlogOut)
	if err != nil {
		return err
	}
	warnings = append(warnings, svcWarnings...)
	for k, v := range svcEnv {
		channel[k] = v
	}
	// Network recording: the node's HTTP(S) traffic goes through reproflow's proxy.
	mode, source, err := netMode(p.netFlag, node, p.rerunNetwork)
	if err != nil {
		return err
	}
	if mode == netrec.Observe && p.serve != nil {
		mode = "" // a service node: its clients' traffic is what counts (uses), not the server's
	}
	var netSess *netSession
	if mode != "" {
		dir := strings.TrimSuffix(p.runlogOut, ".runlog.json") + ".net"
		if p.runlogOut == "" {
			if dir, err = os.MkdirTemp("", "reproflow-net-"); err != nil {
				return err
			}
			warnings = append(warnings, "--no-runlog: the network recording is in "+dir+", referenced by no runlog")
		}
		var netEnv map[string]string
		if netSess, netEnv, err = startNet(mode, source, dir, baseEnv["SSL_CERT_FILE"]); err != nil {
			return err
		}
		for k, v := range netEnv {
			channel[k] = v
		}
	}
	// The values go to the wrapper as a file of NAME=value lines (RF_ENV_FILE), which
	// it reads verbatim: spaces, quotes and JSON survive, and nothing of the node's
	// env lands in this process's own env (where `nix run` would see it).
	envFile, err := os.CreateTemp("", "reproflow-env-")
	if err != nil {
		return err
	}
	defer os.Remove(envFile.Name())
	for _, k := range sortedStringKeys(channel) {
		fmt.Fprintf(envFile, "%s=%s\n", k, channel[k])
	}
	if err := envFile.Close(); err != nil {
		return err
	}
	// The wrapper takes the node's declared inputs from its environment by name
	// (for container platforms). In repro mode they come only through RF_ENV,
	// so a value left in this shell can't reach the node unrecorded.
	if p.envMode != "inherit" {
		for _, name := range node.DeclaredEnv() {
			// A declared input set in this shell but not passed with --env is dropped:
			// say so loudly (e.g. CUDA_VISIBLE_DEVICES: the node would see every GPU).
			if v, set := os.LookupEnv(name); set {
				if _, passed := channel[name]; !passed {
					logf("WARNING: %s=%s is set in this shell but does not reach the node: in repro mode declared "+
						"inputs come only from --env (pass --env %s=%s, or --env_mode inherit)", name, v, name, v)
					warnings = append(warnings, fmt.Sprintf("%s was set in the calling shell but not passed (--env); the node ran without it", name))
				}
			}
			_ = os.Unsetenv(name)
		}
	}
	// The node's cache: the wrapper takes it from RF_CACHE_DIR (its XDG_CACHE_HOME).
	cacheDirPath, nodeCache, err := prepareNodeCache(flakeRef, ct.Spec, ct.Node, p.coldCache)
	if err != nil {
		return fmt.Errorf("node cache: %w", err)
	}
	if p.coldCache {
		defer os.RemoveAll(cacheDirPath)
	}
	logf("Cache: %s (%s)", cacheDirPath, nodeCache.State)
	_ = os.Setenv("RF_CACHE_DIR", cacheDirPath)
	_ = os.Setenv("RF_ENV_MODE", p.envMode)
	_ = os.Setenv("RF_ENV_FILE", envFile.Name())
	_ = os.Unsetenv("RF_ENV")
	_ = os.Unsetenv("RF_ENV_PASS")
	_ = os.Unsetenv("RF_RUNTIME_ENV")

	localPath := detectLocalFlakePath(flakeRef)
	flakeHash, sourceIdentity := hashLocalFlakePath(nix.Mode(opts.Mode), localPath, p.localSourceMode)
	logDirtySource(localPath, sourceIdentity)
	executorInfo := currentExecutorInfo()
	var inherited map[string]string
	if p.envMode == "inherit" {
		inherited = p.hostEnv
	}
	registerProjectFingerprints(ct.Dir)
	plans := planArtifacts(ct.Spec, ct.Node, args, envLookup(channel, node.Env, inherited), mustGetwd(), identityPath)
	if p.rerunArtifacts != nil {
		stateWarnings, err := replayStates(plans, p.rerunArtifacts, p.restoreState)
		if err != nil {
			return err
		}
		warnings = append(warnings, stateWarnings...)
	} else if p.restoreState {
		return fmt.Errorf("--restore-state replays a runlog: reproflow run RUNLOG --restore-state")
	}
	cwd := mustGetwd()
	scanBefore, scanned := scanTree(cwd)
	runID := runlog.NewRunID()
	hooks := nix.RunHooks{}
	if serveSess != nil {
		serveSess.start(identityWhat(ct, node, plans, declared, overrides, seedInfo, flakeHash, sourceIdentity,
			reproducibilityLabel(p.envMode, overrides)), runID)
		hooks = serveSess.hooks()
	}
	exec := executeFlakeTargetWith(nix.Mode(opts.Mode), flakeRef, args, hooks)
	var serviceRun *runlog.ServiceRun
	if serveSess != nil {
		serviceRun = serveSess.finish(exec.ExitCode)
		if serveSess.stoppedOnRequest() {
			exec.Status, exec.ExitCode = "success", 0 // stopped as intended; the service's own code is in its output
		} else if exec.Status == "success" {
			exec.Status = "failure" // a service that ends on its own didn't do its job
			warnings = append(warnings, "the service ended on its own: "+serviceRun.Stop)
		}
	}
	services, svcStopWarnings := svcUses.stop()
	warnings = append(warnings, svcStopWarnings...)
	var network *runlog.Network
	if netSess != nil {
		var netWarnings []string
		network, netWarnings = netSess.stop()
		warnings = append(warnings, netWarnings...)
	}
	artifactRecords := finishArtifacts(plans)
	var undeclared []string
	if scanned {
		var declaredPaths []string
		for _, pl := range plans {
			declaredPaths = append(declaredPaths, pl.path)
		}
		undeclared = undeclaredWrites(cwd, scanBefore, declaredPaths)
		if len(undeclared) > 0 {
			warnings = append(warnings, "the run wrote outside its declared artifacts: "+strings.Join(undeclared, ", ")+
				" - declare them (an output, or state if a later run reads them) so they are recorded")
		}
	}
	var comparison map[string]string
	if p.rerunArtifacts != nil {
		comparison = artifacts.Compare(p.rerunArtifacts, artifactRecords)
	}
	warnings = append(warnings, artifactWarnings(artifactRecords)...)

	if p.noRunlog {
		return exitError(exec.ExitCode)
	}

	maskedFileValues, _ := maskCredentials(fileValues)
	hostRecorded, hostMasked := recordedHostEnv(p.envMode, p.hostEnv)
	var profile *runlog.RuntimeProfile
	if node.Profile != nil {
		profile = &runlog.RuntimeProfile{Name: node.Profile.Name, Frameworks: node.Profile.Frameworks, Family: node.Profile.Family, Level: node.Profile.Level, Env: node.Profile.Env}
	}
	// env_vars records --env only (without a seed variable, which is an option);
	// env file values are recorded separately. A rerun merges them the same way.
	cliOverrides := map[string]string{}
	for k, v := range p.overrides {
		if _, isOption := options[k]; !isOption || node.IsEnvOption(k) {
			cliOverrides[k] = v
		}
	}
	envConfig := runlog.EnvConfig{Mode: p.envMode, EnvVars: maskedEnv(cliOverrides)}
	if len(fileValues) > 0 {
		envConfig.EnvFilePath = p.envFile
		if envConfig.EnvFilePath == "" {
			envConfig.EnvFilePath = p.envFileRecorded
		}
		envConfig.EnvFileHash = fileHash
		envConfig.EnvFileValues = maskedFileValues
	}

	rl := runlog.RunLog{
		SchemaVersion:    runlog.SchemaVersion,
		ReproflowVersion: runlog.ReproflowVersion,
		RunID:            runID,
		CreatedAt:        exec.CreatedAtUTC,
		DurationSeconds:  exec.Duration.Seconds(),
		Status:           exec.Status,
		Target: runlog.Target{
			Kind: runlog.TargetKindFlake,
			Flake: &runlog.FlakeTarget{
				UserFlakeRef:        flakeRef,
				ResolvedFlakeRef:    flakeRef,
				LocalFlakePath:      localPath,
				FlakeHash:           flakeHash,
				LocalSourceIdentity: sourceIdentity,
				LocalSourceMode:     p.localSourceMode,
			},
		},
		Executor: executorInfo,
		Invocation: runlog.Invocation{
			Args:                          args,
			WorkingDirectory:              mustGetwd(),
			HostEnvironment:               hostRecorded,
			HostEnvironmentMasked:         hostMasked,
			HostEnvironmentFromRerunShell: p.hostFromShell,
			NodeEnvAssembly:               "node",
			HostRequirements:              spec.RequirementNames(node.HostRequirements),
			HostRequirementChecks:         hostRequirementRecords(node, currentEnvMap()),
			NodeCache:                     nodeCache,
			CredentialSalt:                credSalt,
			CredentialFingerprints:        credFingerprints,
			OverrideWarnings:              overrideWarnings,
			Options:                       maskedEnv(declaredOrNil(declared)),
			Seed:                          seedInfo,
			EnvConfig:                     envConfig,
			RuntimeEnv:                    effectiveEnv,
			RuntimeProfile:                profile,
			Parameters:                    parameters,
		},
		Platform:        runlog.Platform{System: nix.CurrentSystemOrEmpty(nix.Mode(opts.Mode))},
		Profiling:       exec.Profiling,
		IO:              runlog.IO{Stdout: exec.Output.Stdout, Stderr: exec.Output.Stderr},
		Exit:            runlog.ExitInfo{ExitCode: exec.ExitCode},
		RuntimeReport:   collectRuntimeReport(reportPath, seedInfo, reportExpected),
		Reproducibility: reproducibilityLabel(p.envMode, overrides),
		Warnings:        warnings,
		RerunOf:         p.rerunOf,

		Artifacts:          artifactRecords,
		ArtifactComparison: comparison,
		UndeclaredWrites:   undeclared,
		Network:            network,
		Service:            serviceRun,
		Services:           services,
	}
	if err := runlog.WriteRunLog(p.runlogOut, &rl); err != nil {
		return fmt.Errorf("failed to write runlog: %w", err)
	}
	addSnapshotRoots(p.runlogOut, artifactRecords)
	logRuntimeReport(rl.RuntimeReport)
	logArtifacts(artifactRecords, comparison)
	for _, w := range warnings {
		logf("WARNING: %s", w)
	}
	logf("Reproducibility: %s", describeReproducibility(rl.Reproducibility, len(overrides)))
	logf("Run log written to %s", p.runlogOut)
	return exitError(exec.ExitCode)
}

// describeReproducibility explains the run label in the log.
func describeReproducibility(label string, overrides int) string {
	switch label {
	case "baseline":
		return "baseline (the node's own env only: no overrides, no host env)"
	case "overridden":
		return fmt.Sprintf("overridden (%d override(s), recorded for replay)", overrides)
	case "inherited_host_env":
		return "inherited_host_env (the host env was inherited; recorded, credentials masked)"
	}
	return label
}

// cachedBaseEnv returns the scaffold's base env of a compiled project (the
// flake's runtimeEnv attribute). It only depends on flake.nix and flake.lock,
// so it is evaluated once per content of those files and cached under the
// user's cache directory (~/.cache/reproflow); runs then need a single nix call.
func cachedBaseEnv(mode nix.Mode, dir string) map[string]string {
	h := sha256.New()
	for _, name := range []string{"flake.nix", "flake.lock"} {
		data, _ := os.ReadFile(filepath.Join(dir, name))
		h.Write([]byte(name))
		h.Write(data)
	}
	path := filepath.Join(cacheDir(), "base-env", hex.EncodeToString(h.Sum(nil))[:16]+".json")
	if data, err := os.ReadFile(path); err == nil {
		var env map[string]string
		if json.Unmarshal(data, &env) == nil {
			return env
		}
	}
	env := evalRuntimeEnv(mode, dir)
	if len(env) > 0 {
		if data, err := json.Marshal(env); err == nil && os.MkdirAll(filepath.Dir(path), 0o755) == nil {
			_ = os.WriteFile(path, data, 0o644)
		}
	}
	return env
}

// legacyEnvAssembly marks runs of nodes not compiled with `reproflow compile`:
// their wrapper does not bake its env, so reproflow still assembles it.
const legacyEnvAssembly = "executor (legacy: node not compiled with `reproflow compile`)"

func legacyOverrides(cfg runlog.EnvConfig) map[string]string {
	return mergeEnv(cfg.EnvFileValues, cfg.EnvVars)
}

func declaredOrNil(m map[string]string) map[string]string {
	if len(m) == 0 {
		return nil
	}
	return m
}

func exitError(code int) error {
	if code != 0 {
		return fmt.Errorf("nix run exited with code %d", code)
	}
	return nil
}

// setProcessEnv replaces this process's environment (used to replay the host
// env of an inherit-mode run, so `nix run` and the node inherit exactly it).
func setProcessEnv(env map[string]string) {
	os.Clearenv()
	keys := make([]string, 0, len(env))
	for k := range env {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		_ = os.Setenv(k, env[k])
	}
}

// replayableHostEnv returns the host env a rerun should use: the recorded one
// for inherit-mode runs (masked values from the current shell), else the shell.
func replayableHostEnv(log *runlog.RunLog, mode string) (env map[string]string, fromShell []string, replay bool) {
	shell := currentEnvMap()
	if mode != "inherit" || log.Invocation.HostEnvironment == nil {
		return shell, nil, false
	}
	env, fromShell, missing := unmaskFromShell(log.Invocation.HostEnvironment, shell)
	for _, k := range missing {
		logf("WARNING: %s was masked in the runlog and is not set in this shell; rerunning without it", k)
	}
	// nix itself must keep working in this shell.
	for _, k := range []string{"PATH", "HOME", "NIX_PATH", "NIX_PROFILES", "NIX_SSL_CERT_FILE", "NIX_CONF_DIR", "TMPDIR"} {
		if _, ok := env[k]; !ok {
			if v, ok := shell[k]; ok {
				env[k] = v
			}
		}
	}
	return env, fromShell, true
}

// unmaskRecorded fills masked recorded values (e.g. env file values) from the shell.
func unmaskRecorded(values map[string]string) map[string]string {
	if values == nil {
		return nil
	}
	out, _, missing := unmaskFromShell(values, currentEnvMap())
	for _, k := range missing {
		logf("WARNING: %s was masked in the runlog and is not set in this shell; rerunning without it", k)
	}
	return out
}

// wrapperTakesVerbatimValues: whether the project's node wrappers read override
// values verbatim (flakes from rf-py since RF_ENV_PASS); older ones split on spaces.
func wrapperTakesVerbatimValues(dir string) bool {
	b, err := os.ReadFile(filepath.Join(dir, "flake.nix"))
	return err == nil && bytes.Contains(b, []byte("RF_ENV_PASS"))
}

// staleInputs lists the authored inputs (spec "inputs": file -> sha256) whose
// content differs from what the spec was compiled from.
func staleInputs(dir string, s *spec.Spec) []string {
	inputs, _ := s.Raw["inputs"].(map[string]any)
	var changed []string
	for _, name := range sortedAnyKeys(inputs) {
		want, _ := inputs[name].(string)
		data, err := os.ReadFile(filepath.Join(dir, name))
		if err != nil {
			changed = append(changed, name+" (missing)")
			continue
		}
		sum := sha256.Sum256(data)
		if want != "" && hex.EncodeToString(sum[:]) != want {
			changed = append(changed, name)
		}
	}
	return changed
}

func sortedAnyKeys(m map[string]any) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

// untrackedSources lists files under the source roots that git doesn't track
// (and doesn't ignore). Not a git repository: nothing to say.
func untrackedSources(dir string, roots []string) []string {
	if len(roots) == 0 {
		return nil
	}
	args := append([]string{"ls-files", "--others", "--exclude-standard", "--"}, roots...)
	out, code := gitRun(dir, args...)
	if code != 0 {
		return nil
	}
	var files []string
	for _, f := range strings.Split(strings.TrimSpace(out), "\n") {
		if f != "" && !strings.Contains(f, "__pycache__") {
			files = append(files, f)
		}
	}
	if len(files) > 5 {
		files = append(files[:5], fmt.Sprintf("and %d more", len(files)-5))
	}
	return files
}
