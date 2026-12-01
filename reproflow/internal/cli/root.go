package cli

import (
	"fmt"
	"os"
	"strings"

	"reproflow/internal/nix"
)

type Mode string

const (
	ModeCheck  Mode = "check"
	ModeNix    Mode = "nix"
	ModeDocker Mode = "docker"
)

type GlobalOptions struct {
	Mode Mode
}

func defaultMode() Mode {
	if nix.Have("nix") {
		return ModeNix
	}
	return ModeDocker
}

func usage() {
	fmt.Fprintf(os.Stderr, `Usage: reproflow [options] <command> [ref] [args]

Reproducible runs of compiled projects (reproflow.spec.json + flake.nix in [ref]).

Global Options:
  -m, --mode   Execution mode: check (default), nix, docker

Project commands (language plugin: $RF_PLUGINS, else reproflow-plugin-* on PATH):
  check        Plugin checks + spec schema, artifacts, git tracking, freshness    [--plugin NAME]
  compile      Plugin writes reproflow.spec.json + flake.nix; lock nix inputs     [--force] [--plugin NAME]
               [--commit [-m MSG]]: commit the derived files + the inputs they came from
  explain      Show every effective value and where it came from                  [--node NAME]
  variant      Copy of the project with a change set the plugin applies (other     --out DIR --set JSON
               dependency pins, interpreter, ...), relocked and compiled           [--force] [--plugin NAME]
  onboard      check -> compile -> ship                                           [--force] [--plugin NAME] [--commit [-m MSG]]
  push         Tag and push the image (dry run unless --execute)                  --to REGISTRY [--execute]
  runs         List this project's runs (runlogs live outside the worktree)       [--node NAME] [--last]
  show         Show a runlog readably (default: the project's last run)          [RUNLOG] [--node NAME] [--json]
  export parma Node declarations for parma-light; adds a numeric image tag      [--node NAME]... [--out FILE] [--spec-only] [--with-entrypoint]
               [--image-name NAME] [--image-version N] [--no-retag] [--with-entrypoint]

  metadata     Show metadata about the node
  hash         sha256 hash of nix flake output (node)

  relock       Resolve and lock dependences (wraps nix flake update)   [--commit [-m MSG]]
  build        Build your component (wraps nix build)
  run          Run your component (wraps nix run + run logging)
               compiled projects: [--seed N] (applied through the node's seed binding)
               services the node uses: [--service NAME=URL] [--no-service-identity]
               [--no-service-record] [--allow-identity-change]
               network: [--net record|audit|off] (undeclared: observed, the hosts are noted)
               [--allow-stale]: run although pyproject/lock changed since compile or sources are untracked
  serve        Run a service node behind a gateway: readiness, identity document     [--listen HOST:PORT]
               (/.well-known/reproflow) and identity headers; Ctrl-C stops it      [--no-identity] [run options]
  resend       Send a runlog's recorded service requests again and compare answers  [--service NAME] [--to URL]
               (a service's determinism, or a rebuilt service against a recording) [--ignore F,..] [--header 'K: V']
  live         Relock + run
  ship         Build container and load into docker (+ provenance check if compiled)  [--quiet] [nix build flags]
  sail         Run a node in its image (wraps docker run)                         [--node N] [--seed N] [--out HOST[:CONTAINER]] [--gpus G] [--shm-size S] [--cold] [--docker-arg ARG]... [-- ARGS]
               compiled projects: [--node NAME] [--out DIR, mounted at /work/out] [--seed N]
               [--gpus all|device=N|none] [--shm-size 1g] [--runlog-out FILE]

  develop      Enter dev shell (wraps nix develop)
  check-build  Check flake build-reproducibility
  help         Show this help
`)
}

func logf(format string, args ...interface{}) {
	fmt.Fprintf(os.Stderr, "[reproflow] "+format+"\n", args...)
}

func Execute(args []string) error {
	opts := GlobalOptions{
		Mode: ModeCheck,
	}

	cmdName := ""
	var extraCmdArgs []string
	var extraRunArgs []string
	var flakeRef string

	// ----------------------------
	// Global options + command
	// ----------------------------
	for len(args) > 0 {
		a := args[0]
		if !strings.HasPrefix(a, "-") {
			cmdName = a
			args = args[1:]
			break
		}
		switch {
		case a == "-m":
			if len(args) < 2 {
				return fmt.Errorf("-m requires a value")
			}
			opts.Mode = Mode(args[1])
			args = args[2:]
		case strings.HasPrefix(a, "--mode="):
			opts.Mode = Mode(strings.TrimPrefix(a, "--mode="))
			args = args[1:]
		case a == "-h" || a == "--help":
			cmdName = "help"
			args = args[1:]
		default:
			return fmt.Errorf("unknown global option: %s", a)
		}
	}

	if cmdName == "" {
		cmdName = "help"
	}

	if opts.Mode == ModeCheck {
		opts.Mode = defaultMode()
	}

	// Optional flakeRef for most commands
	if cmdName != "new" && cmdName != "refresh" && cmdName != "help" && cmdName != "export" {
		if len(args) > 0 && args[0] != "--" && !strings.HasPrefix(args[0], "-") {
			flakeRef = args[0]
			args = args[1:]
		}
	}

	// Command-local parsing of '--' passthrough (for run/live/sail)
	for len(args) > 0 {
		if args[0] == "--" {
			if cmdName == "run" || cmdName == "live" || cmdName == "sail" || cmdName == "serve" {
				args = args[1:]
				extraRunArgs = append(extraRunArgs, args...)
				args = nil
				break
			}
			return fmt.Errorf("'--' passthrough is only allowed for run, live, serve and sail (got '%s')", cmdName)
		}
		extraCmdArgs = append(extraCmdArgs, args[0])
		args = args[1:]
	}

	if flakeRef == "" && cmdName != "new" && cmdName != "refresh" && cmdName != "help" {
		cwd, _ := os.Getwd()
		flakeRef = cwd
	}

	switch cmdName {
	case "help":
		usage()
		return nil

	case "metadata":
		return cmdMetadata(opts, flakeRef)

	case "develop":
		return cmdDevelop(opts, flakeRef, extraCmdArgs)

	case "relock":
		return cmdRelock(opts, flakeRef, extraCmdArgs)

	case "build":
		return cmdBuild(opts, flakeRef, extraCmdArgs)

	case "run":
		return cmdRun(opts, flakeRef, extraCmdArgs, extraRunArgs)

	case "serve":
		return cmdServe(opts, flakeRef, extraCmdArgs, extraRunArgs)

	case "resend":
		return cmdResend(flakeRef, extraCmdArgs)

	case "live":
		return cmdLive(opts, flakeRef, extraCmdArgs, extraRunArgs)

	case "ship":
		return cmdShip(opts, flakeRef, extraCmdArgs)

	case "sail":
		return cmdSail(opts, flakeRef, extraCmdArgs, extraRunArgs)

	case "hash":
		return cmdHash(opts, flakeRef)

	case "check-build":
		return cmdCheck(opts, flakeRef)

	case "check":
		return cmdProjectCheck(flakeRef, extraCmdArgs)

	case "compile":
		return cmdCompile(opts, flakeRef, extraCmdArgs)

	case "variant":
		return cmdVariant(opts, flakeRef, extraCmdArgs)

	case "explain":
		return cmdExplain(flakeRef, extraCmdArgs)

	case "onboard":
		return cmdOnboard(opts, flakeRef, extraCmdArgs)

	case "push":
		return cmdPush(flakeRef, extraCmdArgs)

	case "runs":
		return cmdRuns(flakeRef, extraCmdArgs)

	case "show":
		return cmdShow(flakeRef, extraCmdArgs)

	case "export":
		return cmdExport(flakeRef, extraCmdArgs)

	default:
		// Pass-through to nix
		full := append([]string{cmdName, flakeRef}, extraCmdArgs...)
		logf("%s %s %s", cmdName, flakeRef, strings.Join(extraCmdArgs, " "))
		return nix.RunInteractive(nix.Mode(opts.Mode), full...)
	}
}

// helper to detect runlog input
func isRunLogPath(target string) bool {
	if strings.HasSuffix(target, ".json") {
		if _, err := os.Stat(target); err == nil {
			return true
		}
	}
	return false
}
