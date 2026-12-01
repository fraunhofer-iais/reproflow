package nix

import (
	"bytes"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strings"
	"syscall"
)

type Mode string

const (
	ModeNix    Mode = "nix"
	ModeDocker Mode = "docker"
)

const defaultExperimental = "nix-command flakes"

func Have(cmd string) bool {
	_, err := exec.LookPath(cmd)
	return err == nil
}

func experimentalFeatures() string {
	if v := os.Getenv("NIX_EXPERIMENTAL"); v != "" {
		return v
	}
	return defaultExperimental
}

func nixArgs(base []string) []string {
	args := []string{
		"--option", "sandbox", "true",
		"--option", "pure-eval", "true",
		// reproflow reports uncommitted changes itself, once per run and scoped
		// to the project (see logDirtySource), instead of once per nix call.
		"--option", "warn-dirty", "false",
		"--extra-experimental-features", experimentalFeatures(),
		"--log-format", "raw",
	}
	return append(args, base...)
}

func RunInteractive(mode Mode, baseArgs ...string) error {
	if mode == ModeDocker {
		return fmt.Errorf("mode='docker' not implemented yet")
	}
	if !Have("nix") {
		return fmt.Errorf("'nix' not found")
	}
	args := nixArgs(baseArgs)
	cmd := exec.Command("nix", args...)
	cmd.Stdin = os.Stdin
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	return cmd.Run()
}

// Command returns a nix command with reproflow's options (pure evaluation,
// sandbox, experimental features), for callers that need the *exec.Cmd.
func Command(baseArgs ...string) *exec.Cmd {
	return exec.Command("nix", nixArgs(baseArgs)...)
}

func RunCapture(mode Mode, baseArgs ...string) (string, error) {
	if mode == ModeDocker {
		return "", fmt.Errorf("mode='docker' not implemented yet")
	}
	if !Have("nix") {
		return "", fmt.Errorf("'nix' not found")
	}
	args := nixArgs(baseArgs)
	cmd := exec.Command("nix", args...)
	var out bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = os.Stderr
	err := cmd.Run()
	return strings.TrimSpace(out.String()), err
}

type CmdOutput struct {
	Stdout   string
	Stderr   string
	ExitCode int
	Profile  *CmdProfile
}

func RunCaptureWithExit(mode Mode, baseArgs ...string) (CmdOutput, error) {
	return RunCaptureWithHooks(mode, RunHooks{}, baseArgs...)
}

// RunHooks let a caller watch and control a captured command (service nodes).
type RunHooks struct {
	ProcessGroup bool              // own process group: a stop signal reaches every child
	OnStart      func(*os.Process) // called once the command runs
	Output       io.Writer         // gets a copy of stdout and stderr as they arrive
}

func RunCaptureWithHooks(mode Mode, hooks RunHooks, baseArgs ...string) (CmdOutput, error) {
	if mode == ModeDocker {
		return CmdOutput{}, fmt.Errorf("mode='docker' not implemented yet")
	}
	if !Have("nix") {
		return CmdOutput{}, fmt.Errorf("'nix' not found")
	}
	args := nixArgs(baseArgs)
	cmd := exec.Command("nix", args...)
	var outBuf, errBuf bytes.Buffer
	stdout, stderr := io.MultiWriter(os.Stdout, &outBuf), io.MultiWriter(os.Stderr, &errBuf)
	if hooks.Output != nil {
		stdout, stderr = io.MultiWriter(stdout, hooks.Output), io.MultiWriter(stderr, hooks.Output)
	}
	cmd.Stdout, cmd.Stderr = stdout, stderr
	if hooks.ProcessGroup {
		cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	}

	if err := cmd.Start(); err != nil {
		return CmdOutput{}, err
	}
	if hooks.OnStart != nil {
		hooks.OnStart(cmd.Process)
	}
	monitor := startCmdProfileMonitor(cmd.Process.Pid)
	err := cmd.Wait()
	profile := monitor.Stop()
	exitCode := 0
	if err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			exitCode = ee.ExitCode()
		} else {
			exitCode = -1
		}
	}
	return CmdOutput{
		Stdout:   outBuf.String(),
		Stderr:   errBuf.String(),
		ExitCode: exitCode,
		Profile:  profile,
	}, err
}

func CurrentSystemOrEmpty(mode Mode) string {
	if mode == ModeDocker {
		return ""
	}
	out, err := RunCapture(mode, "eval", "--impure", "--expr", "builtins.currentSystem", "--raw")
	if err != nil {
		return ""
	}
	return out
}

func RunExternal(name string, args ...string) error {
	cmd := exec.Command(name, args...)
	cmd.Stdin = os.Stdin
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	return cmd.Run()
}

func RunExternalWithInput(name string, args []string, input []byte) error {
	cmd := exec.Command(name, args...)
	cmd.Stdin = bytes.NewReader(input)
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	return cmd.Run()
}

func RunExternalCapture(name string, args ...string) (string, error) {
	cmd := exec.Command(name, args...)
	var out bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = os.Stderr
	err := cmd.Run()
	return strings.TrimSpace(out.String()), err
}
