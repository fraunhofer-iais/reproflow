package cli

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"

	"reproflow/internal/nix"
	"reproflow/internal/runlog"
)

// cmdRun handles `reproflow run ...`.
//
// - Target is a flake ref         → run flake, apply env overrides, log host + runtime env.
// - Target is a runlog.json file  → rerun using original env config, with optional new overrides.
func cmdRun(opts GlobalOptions, target string, extraCmdArgs []string, extraRunArgs []string) error {
	return cmdRunWith(opts, target, extraCmdArgs, extraRunArgs, nil)
}

// cmdRunWith: `run`, and `serve` (serve != nil: the node is a service behind a gateway).
func cmdRunWith(opts GlobalOptions, target string, extraCmdArgs []string, extraRunArgs []string, serve *serveConfig) error {
	// Parse run-specific flags:
	//   --runlog-out <path>
	//   --no-runlog
	//   --allow-changed-target
	//   --env-file <path>
	//   --env KEY=VAL [KEY2=VAL2 ...]
	//   --env_mode repro|inherit
	runlogOut := ""
	noRunlog := false
	allowChangedTarget := false
	localSourceMode := "git"

	envMode := "repro"
	envModeExplicit := false // a rerun keeps the recorded mode unless one is given
	envFilePath := ""
	envVars := map[string]string{}
	var seedFlag *int64
	withoutOverrides := false
	coldCache := false                                  // compiled nodes: run with an empty, temporary cache
	allowStale := false                                 // run although pyproject.toml/the lock changed since `reproflow compile`
	restoreState := false                               // replays: start from the replayed run's state snapshots
	netFlag := ""                                       // network recording mode (overrides the node's and a replay's)
	outputsTo := ""                                     // replays: write the outputs under this directory
	svc := serviceFlags{endpoints: map[string]string{}} // services the node uses

	var remaining []string
	args := extraCmdArgs

	for len(args) > 0 {
		switch args[0] {
		case "--runlog-out":
			if len(args) < 2 {
				return fmt.Errorf("--runlog-out requires a path")
			}
			runlogOut = args[1]
			args = args[2:]

		case "--no-runlog":
			noRunlog = true
			args = args[1:]

		case "--allow-changed-target":
			allowChangedTarget = true
			args = args[1:]

		case "--local-source-identity":
			if len(args) < 2 {
				return fmt.Errorf("--local-source-identity requires a mode")
			}
			if args[1] != "auto" && args[1] != "git" && args[1] != "content" {
				return fmt.Errorf("--local-source-identity must be one of: git, auto, content")
			}
			localSourceMode = args[1]
			args = args[2:]

		case "--env-file":
			if len(args) < 2 {
				return fmt.Errorf("--env-file requires a path")
			}
			envFilePath = args[1]
			args = args[2:]

		case "--seed":
			if len(args) < 2 {
				return fmt.Errorf("--seed requires an integer")
			}
			v, err := strconv.ParseInt(args[1], 10, 64)
			if err != nil {
				return fmt.Errorf("--seed must be an integer, got %q", args[1])
			}
			seedFlag = &v
			args = args[2:]

		case "--env_mode":
			if len(args) < 2 {
				return fmt.Errorf("--env_mode requires a value (repro|inherit)")
			}
			envMode = args[1]
			if envMode != "repro" && envMode != "inherit" {
				return fmt.Errorf("invalid --env_mode=%q (expected repro|inherit)", envMode)
			}
			envModeExplicit = true
			args = args[2:]

		case "--without-overrides":
			withoutOverrides = true
			args = args[1:]

		case "--cold":
			coldCache = true
			args = args[1:]

		case "--allow-stale":
			allowStale = true
			args = args[1:]

		case "--restore-state":
			restoreState = true
			args = args[1:]

		case "--outputs-to":
			if len(args) < 2 {
				return fmt.Errorf("--outputs-to requires a directory")
			}
			abs, err := filepath.Abs(args[1])
			if err != nil {
				return err
			}
			outputsTo = abs
			args = args[2:]

		case "--net":
			if len(args) < 2 {
				return fmt.Errorf("--net requires a mode: audit, record, replay, record-missing or off")
			}
			netFlag = args[1]
			args = args[2:]

		case "--service":
			if len(args) < 2 || !strings.Contains(args[1], "=") {
				return fmt.Errorf("--service requires NAME=URL (the endpoint of a service the node uses)")
			}
			name, endpoint, _ := strings.Cut(args[1], "=")
			if u, err := url.Parse(endpoint); err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
				return fmt.Errorf("--service %s: %q is not an http(s) URL", name, endpoint)
			}
			svc.endpoints[name] = endpoint
			args = args[2:]

		case "--no-service-identity":
			svc.noIdentity = true
			args = args[1:]

		case "--no-service-record":
			svc.noRecord = true
			args = args[1:]

		case "--allow-identity-change":
			svc.allowIdentityChange = true
			args = args[1:]

		case "--env":
			// Consume following KEY=VAL tokens until next flag or end
			args = args[1:]
			for len(args) > 0 && !strings.HasPrefix(args[0], "--") {
				kv := args[0]
				args = args[1:]
				parts := strings.SplitN(kv, "=", 2)
				if len(parts) != 2 {
					return fmt.Errorf("invalid --env assignment %q (expected KEY=VALUE)", kv)
				}
				envVars[parts[0]] = parts[1]
			}

		default:
			remaining = append(remaining, args[0])
			args = args[1:]
		}
	}
	_ = remaining // reserved for future run-local flags

	if target == "" {
		return fmt.Errorf("run: missing target (flake ref or runlog.json)")
	}

	if isRunLogPath(target) {
		if seedFlag != nil {
			return fmt.Errorf("--seed is not supported when rerunning from a runlog (the recorded seed is replayed)")
		}
	} else {
		if withoutOverrides {
			return fmt.Errorf("--without-overrides only applies when rerunning from a runlog")
		}
		// Compiled nodes assemble their own env; reproflow only passes options
		// and overrides and records them.
		if ct := loadCompiledTarget(target); ct != nil {
			return runCompiled(opts, ct, target, compiledRun{
				envMode:         envMode,
				overrides:       envVars,
				envFile:         envFilePath,
				seedFlag:        seedFlag,
				hostEnv:         currentEnvMap(),
				runlogOut:       runlogOut,
				noRunlog:        noRunlog,
				appArgs:         extraRunArgs,
				localSourceMode: localSourceMode,
				coldCache:       coldCache,
				netFlag:         netFlag,
				svc:             svc,
				serve:           serve,
				allowStale:      allowStale,
			})
		}
		if serve != nil {
			return fmt.Errorf("serve: %s is not a compiled project node (reproflow compile)", target)
		}
		if seedFlag != nil {
			return fmt.Errorf("--seed needs a compiled project whose node declares a seed binding (reproflow compile)")
		}
	}

	// Legacy path (nodes not compiled with `reproflow compile`): unchanged
	// behavior, the executor assembles the env.
	envConfigOverride := runlog.EnvConfig{EnvVars: envVars}
	if envModeExplicit || !isRunLogPath(target) {
		envConfigOverride.Mode = envMode
	}
	if envFilePath != "" {
		h, err := hashFile(envFilePath)
		if err != nil {
			return fmt.Errorf("failed to hash env file %q: %w", envFilePath, err)
		}
		values, err := readEnvFile(envFilePath)
		if err != nil {
			return fmt.Errorf("--env-file: %w", err)
		}
		envConfigOverride.EnvFilePath = envFilePath
		envConfigOverride.EnvFileHash = h
		envConfigOverride.EnvFileValues, _ = maskCredentials(values)
	}

	// --- Branch: runlog vs flake ---

	// If the target looks like a runlog.json file, we rerun from the log.
	if isRunLogPath(target) {
		return runFromRunLog(
			opts,
			target,
			envConfigOverride,
			runlogOut,
			noRunlog,
			allowChangedTarget,
			withoutOverrides,
			runExtras{coldCache: coldCache, restoreState: restoreState, net: netFlag, outputsTo: outputsTo, svc: svc},
			extraRunArgs,
		)
	}

	// Flake run: baseline is current host env, then apply envConfigOverride.

	hostEnv := currentEnvMap()

	// Base runtime env from the flake
	logf("Resolving runtime environment for %s", target)
	baseRuntimeEnv := evalRuntimeEnv(nix.Mode(opts.Mode), target)
	logf("Resolved runtime environment for %s (%d entries)", target, len(baseRuntimeEnv))
	logf("Resolving runtime profile for %s", target)
	appRuntimeProfile := evalRuntimeProfile(nix.Mode(opts.Mode), target)
	if appRuntimeProfile != nil {
		logf("Resolved runtime profile: %s", appRuntimeProfile.Name)
	} else {
		logf("No runtime profile declared for %s", target)
	}

	// Effective env config for this run (no previous config yet)
	effectiveEnvConfig := envConfigOverride

	// Actualized runtime env = base + overrides + generic runtime adapter contributions
	runtimeEnv, runtimeProfile, runtimeAdapters := buildRuntimeEnv(baseRuntimeEnv, appRuntimeProfile, hostEnv, effectiveEnvConfig)

	// Apply the final env declaration to the process env so the flake wrapper sees one effective env.
	applyRuntimeInvocationToProcess(runtimeEnv, effectiveEnvConfig)

	return runFromFlakeRef(
		opts,
		target,
		localSourceMode,
		hostEnv,
		runtimeEnv,
		runtimeProfile,
		runtimeAdapters,
		effectiveEnvConfig,
		runlogOut,
		noRunlog,
		extraRunArgs,
	)
}

func seedDisplay(s *runlog.SeedInfo) string {
	switch {
	case s.Value != nil:
		return fmt.Sprintf("%d from %s", *s.Value, s.Source)
	case s.Raw != "":
		return fmt.Sprintf("%q (not an integer) from %s", s.Raw, s.Source)
	default:
		return "unset"
	}
}

// ----------------- Flake execution (new run) -----------------

func runFromFlakeRef(
	opts GlobalOptions,
	flakeRef string,
	localSourceMode string,
	hostEnv map[string]string,
	runtimeEnv map[string]string,
	runtimeProfile *runlog.RuntimeProfile,
	runtimeAdapters []runlog.RuntimeAdapter,
	envConfig runlog.EnvConfig,
	runlogOut string,
	noRunlog bool,
	appArgs []string,
) error {
	// Detect local path + hash for verification
	localPath := detectLocalFlakePath(flakeRef)
	logf("Preparing flake execution for %s", flakeRef)
	flakeHash, localSourceIdentity := hashLocalFlakePath(nix.Mode(opts.Mode), localPath, localSourceMode)
	if localSourceIdentity != "" {
		logf("Resolved local source identity (%s): %s", localSourceMode, localSourceIdentity)
		logDirtySource(localPath, localSourceIdentity)
	} else if flakeHash != "" {
		logf("Resolved local source hash (%s): %s", localSourceMode, flakeHash)
	} else if localPath != "" {
		logf("Could not resolve local source identity for %s", localPath)
	}
	executorInfo := currentExecutorInfo()
	reportPath, err := prepareLegacyRuntimeReport(flakeRef, &runlogOut, noRunlog, runtimeEnv, envConfig)
	if err != nil {
		return err
	}
	execResult := executeFlakeTarget(nix.Mode(opts.Mode), flakeRef, appArgs)

	if !noRunlog {
		hostRecorded, hostMasked := recordedHostEnv(envConfig.Mode, hostEnv)
		rl := runlog.RunLog{
			SchemaVersion:    runlog.SchemaVersion,
			ReproflowVersion: runlog.ReproflowVersion,
			RunID:            runlog.NewRunID(),
			CreatedAt:        execResult.CreatedAtUTC,
			DurationSeconds:  execResult.Duration.Seconds(),
			Status:           execResult.Status,

			Target: runlog.Target{
				Kind: runlog.TargetKindFlake,
				Flake: &runlog.FlakeTarget{
					UserFlakeRef:        flakeRef,
					ResolvedFlakeRef:    flakeRef, // TODO: resolve pinned ref later
					LocalFlakePath:      localPath,
					FlakeHash:           flakeHash,
					LocalSourceIdentity: localSourceIdentity,
					LocalSourceMode:     localSourceMode,
				},
			},
			Executor: executorInfo,

			Invocation: runlog.Invocation{
				Args:             appArgs,
				WorkingDirectory: mustGetwd(),

				HostEnvironment:       hostRecorded,
				HostEnvironmentMasked: hostMasked,
				NodeEnvAssembly:       legacyEnvAssembly,
				RuntimeEnv:            maskedEnv(runtimeEnv),
				RuntimeProfile:        runtimeProfile,
				RuntimeAdapters:       runtimeAdapters,
				EnvConfig:             maskedEnvConfig(envConfig),
			},
			RuntimeReport:   collectRuntimeReport(reportPath, nil, false),
			Reproducibility: reproducibilityLabel(envConfig.Mode, legacyOverrides(envConfig)),
			Platform: runlog.Platform{
				System: nix.CurrentSystemOrEmpty(nix.Mode(opts.Mode)),
			},
			Profiling: execResult.Profiling,
			IO: runlog.IO{
				Stdout: execResult.Output.Stdout,
				Stderr: execResult.Output.Stderr,
			},
			Exit: runlog.ExitInfo{
				ExitCode: execResult.ExitCode,
				Signal:   "",
			},
		}

		if err := runlog.WriteRunLog(runlogOut, &rl); err != nil {
			return fmt.Errorf("failed to write runlog: %w", err)
		}
		logRuntimeReport(rl.RuntimeReport)
		logf("Run log written to %s", runlogOut)
	}
	if execResult.ExitCode != 0 {
		return fmt.Errorf("nix run exited with code %d", execResult.ExitCode)
	}
	return nil
}

// Run options that only compiled nodes understand.
type runExtras struct {
	coldCache    bool   // --cold
	restoreState bool   // --restore-state
	net          string // --net
	outputsTo    string // --outputs-to
	svc          serviceFlags
}

// ----------------- Rerun from runlog -----------------

func runFromRunLog(
	opts GlobalOptions,
	runlogPath string,
	envConfigOverride runlog.EnvConfig,
	runlogOut string,
	noRunlog bool,
	allowChangedTarget bool,
	withoutOverrides bool,
	extras runExtras,
	extraArgs []string,
) error {
	log, err := runlog.ReadRunLog(runlogPath)
	if err != nil {
		return fmt.Errorf("failed to read runlog %s: %w", runlogPath, err)
	}

	if img := log.Target.Image; log.Target.Kind == runlog.TargetKindImage && img != nil && img.ProjectDir != "" {
		return resail(log, runlogOut, allowChangedTarget, extras.restoreState, extras.outputsTo, extraArgs)
	}
	if log.Target.Kind != runlog.TargetKindFlake || log.Target.Flake == nil {
		return fmt.Errorf("runlog target kind %q not supported yet (only flake)", log.Target.Kind)
	}

	return rerunFlake(opts, log, envConfigOverride, runlogOut, noRunlog, allowChangedTarget, withoutOverrides, extras, extraArgs)
}

func rerunFlake(
	opts GlobalOptions,
	log *runlog.RunLog,
	envConfigOverride runlog.EnvConfig,
	runlogOut string,
	noRunlog bool,
	allowChangedTarget bool,
	withoutOverrides bool,
	extras runExtras,
	extraArgs []string,
) error {
	flakeRef := log.Target.Flake.ResolvedFlakeRef
	if flakeRef == "" {
		flakeRef = log.Target.Flake.UserFlakeRef
	}
	if flakeRef == "" {
		return fmt.Errorf("runlog does not contain a flake reference")
	}

	localPath := log.Target.Flake.LocalFlakePath
	flakeHash := log.Target.Flake.FlakeHash
	localSourceIdentity := log.Target.Flake.LocalSourceIdentity
	localSourceMode := log.Target.Flake.LocalSourceMode
	if localSourceMode == "" {
		if localSourceIdentity != "" {
			localSourceMode = "git"
		} else if flakeHash != "" {
			localSourceMode = "content"
		} else {
			localSourceMode = "auto"
		}
	}

	// Verification for local path flakes
	if localPath != "" && (flakeHash != "" || localSourceIdentity != "") {
		currentHash, currentIdentity := hashLocalFlakePath(nix.Mode(opts.Mode), localPath, localSourceMode)
		currentValue := currentIdentity
		originalValue := localSourceIdentity
		label := "identity"
		if flakeHash != "" {
			currentValue = currentHash
			originalValue = flakeHash
			label = "hash"
		}
		if currentValue == "" {
			msg := fmt.Sprintf("could not compute current local flake %s for %q", label, localPath)
			if !allowChangedTarget {
				return fmt.Errorf("%s", msg)
			}
			logf("WARNING: %s (continuing because --allow-changed-target is set)", msg)
		} else if currentValue != originalValue {
			msg := fmt.Sprintf(
				"local flake at %q has changed (original %s %s, current %s)",
				localPath,
				label,
				originalValue,
				currentValue,
			)
			if !allowChangedTarget {
				return fmt.Errorf("%s; refusing to rerun", msg)
			}
			logf("WARNING: %s (continuing because --allow-changed-target is set)", msg)
		}
	}

	// Effective env config contains original from runlog + overrides from CLI.
	// The recorded env mode is kept unless --env_mode is given explicitly.
	recorded := log.Invocation.EnvConfig
	recorded.EnvVars = unmaskRecorded(recorded.EnvVars)
	if withoutOverrides {
		logf("Replaying without the recorded overrides")
		recorded.EnvVars, recorded.EnvFilePath, recorded.EnvFileHash, recorded.EnvFileValues = nil, "", "", nil
	}
	effectiveEnvConfig := mergeEnvConfig(recorded, envConfigOverride)
	if effectiveEnvConfig.Mode == "" {
		effectiveEnvConfig.Mode = "repro"
	}

	// Inherit-mode runs replay the recorded host env (masked values from this shell).
	hostEnvNew, hostFromShell, replay := replayableHostEnv(log, effectiveEnvConfig.Mode)

	if ct := loadCompiledTarget(flakeRef); ct != nil {
		run := compiledRun{
			envMode:         effectiveEnvConfig.Mode,
			overrides:       effectiveEnvConfig.EnvVars,
			envFileValues:   unmaskRecorded(effectiveEnvConfig.EnvFileValues),
			envFileHash:     effectiveEnvConfig.EnvFileHash,
			envFileRecorded: effectiveEnvConfig.EnvFilePath,
			seed:            log.Invocation.Seed,
			hostEnv:         hostEnvNew,
			hostFromShell:   hostFromShell,
			replayHostEnv:   replay,
			runlogOut:       runlogOut,
			noRunlog:        noRunlog,
			appArgs:         append(append([]string{}, log.Invocation.Args...), extraArgs...),
			localSourceMode: localSourceMode,
			rerunOf:         log.RunID,
			rerunArtifacts:  log.Artifacts,
			coldCache:       extras.coldCache,
			restoreState:    extras.restoreState,
			netFlag:         extras.net,
			rerunNetwork:    log.Network,
			svc:             extras.svc,
			rerunServices:   log.Services,
			outputsTo:       extras.outputsTo,
			rerunCredSalt:   log.Invocation.CredentialSalt,
			rerunCreds:      log.Invocation.CredentialFingerprints,
		}
		if envConfigOverride.EnvFilePath != "" { // a new env file given at rerun time is read again
			run.envFile, run.envFileValues = envConfigOverride.EnvFilePath, nil
		}
		return runCompiled(opts, ct, flakeRef, run)
	}
	if replay {
		setProcessEnv(hostEnvNew)
	}

	// Base runtime env from flake (re-evaluated)
	baseRuntimeEnv := evalRuntimeEnv(nix.Mode(opts.Mode), flakeRef)
	appRuntimeProfile := evalRuntimeProfile(nix.Mode(opts.Mode), flakeRef)

	// Actualized runtime env for rerun
	runtimeEnvNew, runtimeProfile, runtimeAdapters := buildRuntimeEnv(baseRuntimeEnv, appRuntimeProfile, hostEnvNew, effectiveEnvConfig)

	// Apply the final env declaration to the process env so the flake wrapper sees one effective env.
	applyRuntimeInvocationToProcess(runtimeEnvNew, effectiveEnvConfig)

	// Construct arguments: original + extra
	args := append([]string{}, log.Invocation.Args...)
	args = append(args, extraArgs...)

	executorInfo := currentExecutorInfo()
	reportPath, err := prepareLegacyRuntimeReport(flakeRef, &runlogOut, noRunlog, runtimeEnvNew, effectiveEnvConfig)
	if err != nil {
		return err
	}
	execResult := executeFlakeTarget(nix.Mode(opts.Mode), flakeRef, args)

	if !noRunlog {
		hostRecorded, hostMasked := recordedHostEnv(effectiveEnvConfig.Mode, hostEnvNew)
		newLog := runlog.RunLog{
			SchemaVersion:    log.SchemaVersion,
			ReproflowVersion: runlog.ReproflowVersion,
			RunID:            runlog.NewRunID(),
			CreatedAt:        execResult.CreatedAtUTC,
			DurationSeconds:  execResult.Duration.Seconds(),
			Status:           execResult.Status,
			Target: runlog.Target{
				Kind: runlog.TargetKindFlake,
				Flake: &runlog.FlakeTarget{
					UserFlakeRef:        log.Target.Flake.UserFlakeRef,
					ResolvedFlakeRef:    flakeRef,
					LocalFlakePath:      localPath,
					FlakeHash:           flakeHash,
					LocalSourceIdentity: localSourceIdentity,
					LocalSourceMode:     localSourceMode,
				},
			},
			Executor: executorInfo,
			Invocation: runlog.Invocation{
				Args:             args,
				WorkingDirectory: mustGetwd(),

				HostEnvironment:               hostRecorded,
				HostEnvironmentMasked:         hostMasked,
				HostEnvironmentFromRerunShell: hostFromShell,
				NodeEnvAssembly:               legacyEnvAssembly,
				RuntimeEnv:                    maskedEnv(runtimeEnvNew),
				RuntimeProfile:                runtimeProfile,
				RuntimeAdapters:               runtimeAdapters,
				EnvConfig:                     maskedEnvConfig(effectiveEnvConfig),
			},
			RuntimeReport:   collectRuntimeReport(reportPath, nil, false),
			Reproducibility: reproducibilityLabel(effectiveEnvConfig.Mode, legacyOverrides(effectiveEnvConfig)),
			Platform: runlog.Platform{
				System: nix.CurrentSystemOrEmpty(nix.Mode(opts.Mode)),
			},
			Profiling: execResult.Profiling,
			IO: runlog.IO{
				Stdout: execResult.Output.Stdout,
				Stderr: execResult.Output.Stderr,
			},
			Exit: runlog.ExitInfo{
				ExitCode: execResult.ExitCode,
				Signal:   "",
			},
			RerunOf: log.RunID,
		}

		if err := runlog.WriteRunLog(runlogOut, &newLog); err != nil {
			return fmt.Errorf("failed to write rerun runlog: %w", err)
		}
		logRuntimeReport(newLog.RuntimeReport)
		logf("Rerun log written to %s", runlogOut)
	}
	if execResult.ExitCode != 0 {
		return fmt.Errorf("nix run exited with code %d", execResult.ExitCode)
	}
	return nil
}

// ----------------- Helpers -----------------

func mustGetwd() string {
	wd, err := os.Getwd()
	if err != nil {
		return ""
	}
	return wd
}

func currentEnvMap() map[string]string {
	env := os.Environ()
	m := make(map[string]string, len(env))
	for _, e := range env {
		parts := strings.SplitN(e, "=", 2)
		if len(parts) == 2 {
			m[parts[0]] = parts[1]
		}
	}
	return m
}

func mergeEnv(base map[string]string, overrides map[string]string) map[string]string {
	out := make(map[string]string, len(base)+len(overrides))
	for k, v := range base {
		out[k] = v
	}
	for k, v := range overrides {
		out[k] = v
	}
	return out
}

func buildRuntimeEnv(baseRuntimeEnv map[string]string, appRuntimeProfile *runlog.RuntimeProfile, hostEnv map[string]string, cfg runlog.EnvConfig) (map[string]string, *runlog.RuntimeProfile, []runlog.RuntimeAdapter) {
	runtimeEnv := mergeEnv(baseRuntimeEnv, nil)
	if appRuntimeProfile != nil {
		runtimeEnv = mergeEnv(runtimeEnv, appRuntimeProfile.Env)
	}
	runtimeEnv = mergeEnv(runtimeEnv, cfg.EnvVars)
	adapters := []runlog.RuntimeAdapter{}
	runtimeEnv, adapter := applyHostLibraryBridge(runtimeEnv, hostEnv, cfg.Mode)
	if adapter.Name != "" {
		adapters = append(adapters, adapter)
	}
	return runtimeEnv, appRuntimeProfile, adapters
}

func mergeEnvConfig(base, override runlog.EnvConfig) runlog.EnvConfig {
	merged := base

	if override.Mode != "" {
		merged.Mode = override.Mode
	}
	if override.EnvFilePath != "" {
		merged.EnvFilePath = override.EnvFilePath
		merged.EnvFileHash = override.EnvFileHash
	}

	if merged.EnvVars == nil {
		merged.EnvVars = map[string]string{}
	}
	for k, v := range override.EnvVars {
		merged.EnvVars[k] = v
	}

	return merged
}

// Extract base path from flakeRef if it looks like a local directory.
func detectLocalFlakePath(flakeRef string) string {
	base := flakeRef
	if idx := strings.IndexRune(flakeRef, '#'); idx >= 0 {
		base = flakeRef[:idx]
	}

	if base == "" {
		return ""
	}

	// Quick heuristic: relative or absolute path
	if !strings.HasPrefix(base, ".") && !strings.HasPrefix(base, "/") && !looksLikeWindowsPath(base) {
		return ""
	}

	st, err := os.Stat(base)
	if err != nil || !st.IsDir() {
		return ""
	}

	abs, err := filepath.Abs(base)
	if err != nil {
		return ""
	}
	return abs
}

func looksLikeWindowsPath(p string) bool {
	if len(p) < 2 {
		return false
	}
	// e.g. C:\something
	if ((p[0] >= 'A' && p[0] <= 'Z') || (p[0] >= 'a' && p[0] <= 'z')) && p[1] == ':' {
		return true
	}
	return false
}

func hashLocalFlakePath(mode nix.Mode, absPath string, identityMode string) (string, string) {
	if absPath == "" {
		return "", ""
	}
	if identityMode != "content" {
		if h := gitTreeIdentity(absPath); h != "" {
			return "", h
		}
		if identityMode == "git" {
			return "", ""
		}
	}
	h, err := nix.RunCapture(mode, "hash", "path", absPath)
	if err != nil {
		return "", ""
	}
	return strings.TrimSpace(h), ""
}

func gitTreeIdentity(absPath string) string {
	headOut, err := exec.Command("git", "-C", absPath, "rev-parse", "HEAD").Output()
	if err != nil {
		return ""
	}
	head := strings.TrimSpace(string(headOut))
	if head == "" {
		return ""
	}

	files, err := dirtyFiles(absPath)
	if err != nil {
		return "git:" + head
	}
	if len(files) > 0 {
		// Pin *which* uncommitted changes were built: two different dirty
		// states must not share an identity, or a replay check would pass.
		return "git:" + head + "-dirty-" + dirtyDiffHash(absPath)
	}
	return "git:" + head
}

// dirtyFiles lists tracked files under absPath with uncommitted changes.
// Scoped to the project directory: in a monorepo, edits elsewhere don't
// affect this node (only its directory goes into the build).
func dirtyFiles(absPath string) ([]string, error) {
	out, err := exec.Command("git", "-C", absPath, "status", "--porcelain", "--untracked-files=no", "--", ".").Output()
	if err != nil {
		return nil, err
	}
	// Porcelain paths are relative to the repository root; return them
	// relative to the project directory.
	prefixOut, _ := exec.Command("git", "-C", absPath, "rev-parse", "--show-prefix").Output()
	prefix := strings.TrimSpace(string(prefixOut))
	var files []string
	for _, line := range strings.Split(strings.TrimRight(string(out), "\n"), "\n") {
		if len(line) <= 3 {
			continue
		}
		path := strings.TrimSpace(line[3:])
		if _, renamed, ok := strings.Cut(path, " -> "); ok {
			path = renamed
		}
		files = append(files, strings.TrimPrefix(path, prefix))
	}
	return files, nil
}

// dirtyDiffHash hashes the uncommitted changes (staged and unstaged) under absPath.
func dirtyDiffHash(absPath string) string {
	out, err := exec.Command("git", "-C", absPath, "diff", "HEAD", "--binary", "--", ".").Output()
	if err != nil {
		return "unknown"
	}
	sum := sha256.Sum256(out)
	return hex.EncodeToString(sum[:])[:16]
}

// logDirtySource tells the user once per run that uncommitted changes were built.
func logDirtySource(absPath, identity string) {
	if absPath == "" || !strings.Contains(identity, "-dirty") {
		return
	}
	files, _ := dirtyFiles(absPath)
	shown := files
	if len(shown) > 5 {
		shown = append(append([]string{}, files[:5]...), fmt.Sprintf("… %d more", len(files)-5))
	}
	logf("Source has uncommitted changes, recorded as %s: %s", identity, strings.Join(shown, ", "))
}

// Apply the final runtime env declaration to the current process for the child to see via RF_*.
func applyRuntimeInvocationToProcess(runtimeEnv map[string]string, cfg runlog.EnvConfig) {
	mode := cfg.Mode
	if mode == "" {
		mode = "repro"
	}
	_ = os.Setenv("RF_ENV_MODE", mode)
	_ = os.Unsetenv("RF_ENV_FILE")
	_ = os.Unsetenv("RF_ENV")
	_ = os.Unsetenv("RF_RUNTIME_ENV")

	if cfg.EnvFilePath != "" {
		_ = os.Setenv("RF_ENV_FILE", cfg.EnvFilePath)
	}

	if len(cfg.EnvVars) > 0 {
		var pairs []string
		for k, v := range cfg.EnvVars {
			pairs = append(pairs, fmt.Sprintf("%s=%s", k, v))
		}
		_ = os.Setenv("RF_ENV", strings.Join(pairs, " "))
	}

	if len(runtimeEnv) > 0 {
		var pairs []string
		for k, v := range runtimeEnv {
			pairs = append(pairs, fmt.Sprintf("%s=%s", k, v))
		}
		_ = os.Setenv("RF_RUNTIME_ENV", strings.Join(pairs, " "))
	}
}

func hashFile(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()

	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return "sha256-" + hex.EncodeToString(h.Sum(nil)), nil
}

func executorInfoForPath(name, path string) *runlog.ExecutorInfo {
	if path == "" {
		return nil
	}
	hash, err := hashFile(path)
	if err != nil {
		hash = ""
	}
	return &runlog.ExecutorInfo{
		Name:    name,
		Version: runlog.ReproflowVersion,
		Path:    path,
		Hash:    hash,
	}
}

func currentExecutorInfo() *runlog.ExecutorInfo {
	exe, err := os.Executable()
	if err != nil {
		return &runlog.ExecutorInfo{
			Name:    "reproflow",
			Version: runlog.ReproflowVersion,
		}
	}
	resolved, err := filepath.EvalSymlinks(exe)
	if err == nil && resolved != "" {
		exe = resolved
	}
	return executorInfoForPath("reproflow", exe)
}

// evalRuntimeEnv tries to evaluate <flakeBase>#runtimeEnv as a JSON attrset { key = "val"; ... }.
// Returns nil if the attribute is missing or not parseable.
func evalRuntimeEnv(mode nix.Mode, flakeRef string) map[string]string {
	base := flakeRef
	if idx := strings.IndexRune(flakeRef, '#'); idx >= 0 {
		base = flakeRef[:idx]
	}
	if base == "" {
		return map[string]string{}
	}

	out, err := nix.RunCapture(mode, "eval", base+"#runtimeEnv", "--json")
	if err != nil {
		return map[string]string{}
	}
	out = strings.TrimSpace(out)
	if out == "" {
		return map[string]string{}
	}

	m := map[string]string{}
	if err := json.Unmarshal([]byte(out), &m); err != nil {
		return map[string]string{}
	}
	return m
}

func evalRuntimeProfile(mode nix.Mode, flakeRef string) *runlog.RuntimeProfile {
	base := flakeRef
	appName := ""
	if idx := strings.IndexRune(flakeRef, '#'); idx >= 0 {
		base = flakeRef[:idx]
		appName = flakeRef[idx+1:]
	}
	if base == "" || appName == "" {
		return nil
	}

	out, err := nix.RunCapture(mode, "eval", base+"#runtimeProfiles", "--json")
	if err != nil {
		return nil
	}
	out = strings.TrimSpace(out)
	if out == "" {
		return nil
	}

	var decoded map[string]struct {
		Profile string            `json:"profile"`
		Family  string            `json:"family"`
		Level   string            `json:"level"`
		Env     map[string]string `json:"env"`
	}
	if err := json.Unmarshal([]byte(out), &decoded); err != nil {
		return nil
	}
	profile, ok := decoded[appName]
	if !ok {
		return nil
	}
	return &runlog.RuntimeProfile{
		Name:   profile.Profile,
		Family: profile.Family,
		Level:  profile.Level,
		Env:    profile.Env,
	}
}

// HostLibrariesKey: a legacy (uncompiled) flake lists in its runtimeEnv the
// host libraries its program loads, e.g. a GPU driver's
// ("libfoo.so.1 libbar.so.2"). Their directories go on LD_LIBRARY_PATH.
// Compiled nodes bridge host libraries in their own wrapper instead.
const HostLibrariesKey = "RF_HOST_LIBRARIES"

func applyHostLibraryBridge(runtimeEnv map[string]string, hostEnv map[string]string, envMode string) (map[string]string, runlog.RuntimeAdapter) {
	adapter := runlog.RuntimeAdapter{
		Name: "host_library_bridge",
	}
	libraries := strings.Fields(runtimeEnv[HostLibrariesKey])
	if len(libraries) == 0 {
		return runtimeEnv, runlog.RuntimeAdapter{} // nothing declared: not recorded
	}
	if envMode == "" {
		envMode = "repro"
	}
	if envMode != "repro" {
		adapter.Details = map[string]string{"reason": "env_mode_not_repro"}
		return runtimeEnv, adapter
	}
	out := mergeEnv(runtimeEnv, map[string]string{})
	adapter.Details = map[string]string{}
	var missing []string
	for _, lib := range libraries {
		dir, source := detectHostLibraryDir(lib, hostEnv)
		if dir == "" {
			missing = append(missing, lib)
			continue
		}
		out["LD_LIBRARY_PATH"] = appendPathOnce(out["LD_LIBRARY_PATH"], dir)
		adapter.Applied = true
		adapter.Details[lib] = dir + " (" + source + ")"
	}
	if len(missing) > 0 {
		adapter.Details["not_found"] = strings.Join(missing, " ")
	}
	return out, adapter
}

func detectHostLibraryDir(libraryName string, hostEnv map[string]string) (string, string) {
	if ldPath := hostEnv["LD_LIBRARY_PATH"]; ldPath != "" {
		for _, dir := range strings.Split(ldPath, ":") {
			if dir == "" {
				continue
			}
			if _, err := os.Stat(filepath.Join(dir, libraryName)); err == nil {
				return dir, "host_ld_library_path"
			}
		}
	}
	if _, err := exec.LookPath("ldconfig"); err == nil {
		out, err := exec.Command("ldconfig", "-p").Output()
		if err == nil {
			for _, line := range strings.Split(string(out), "\n") {
				if !strings.Contains(line, libraryName) {
					continue
				}
				fields := strings.Fields(line)
				if len(fields) > 0 {
					candidate := fields[len(fields)-1]
					if strings.HasSuffix(candidate, libraryName) {
						return filepath.Dir(candidate), "ldconfig"
					}
				}
			}
		}
	}
	for _, candidate := range []string{
		"/run/opengl-driver/lib/" + libraryName,
		"/usr/lib/x86_64-linux-gnu/" + libraryName,
		"/usr/lib64/" + libraryName,
		"/usr/lib/wsl/lib/" + libraryName,
	} {
		if _, err := os.Stat(candidate); err == nil {
			return filepath.Dir(candidate), "common_path"
		}
	}
	return "", ""
}

func appendPathOnce(existing string, addition string) string {
	if addition == "" {
		return existing
	}
	if existing == "" {
		return addition
	}
	for _, part := range strings.Split(existing, ":") {
		if part == addition {
			return existing
		}
	}
	return existing + ":" + addition
}
