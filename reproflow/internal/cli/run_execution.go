package cli

import (
	"os"
	"path/filepath"
	"strings"
	"time"

	"reproflow/internal/nix"
	"reproflow/internal/runlog"
)

type flakeExecution struct {
	StartedAt    time.Time
	CreatedAtUTC time.Time
	Duration     time.Duration
	NixArgs      []string
	Output       nix.CmdOutput
	ExitCode     int
	Status       string
	OutputDir    string
	Profiling    *runlog.Profiling
}

func executeFlakeTarget(mode nix.Mode, flakeRef string, appArgs []string) flakeExecution {
	return executeFlakeTargetWith(mode, flakeRef, appArgs, nix.RunHooks{})
}

func executeFlakeTargetWith(mode nix.Mode, flakeRef string, appArgs []string, hooks nix.RunHooks) flakeExecution {
	start := time.Now()
	base := []string{"run", flakeRef}
	if len(appArgs) > 0 {
		base = append(base, "--")
		base = append(base, appArgs...)
	}

	logf("Launching flake target: nix %s", strings.Join(base, " "))
	logf("Waiting for nix build/eval and target startup...")
	out, _ := nix.RunCaptureWithHooks(mode, hooks, base...)
	duration := time.Since(start)
	status := "success"
	if out.ExitCode != 0 {
		status = "failure"
	}
	logf("Flake target finished with status=%s exit_code=%d wallclock=%.2fs", status, out.ExitCode, duration.Seconds())

	outputDir := extractOutputDirArg(appArgs)
	return flakeExecution{
		StartedAt:    start,
		CreatedAtUTC: start.UTC(),
		Duration:     duration,
		NixArgs:      base,
		Output:       out,
		ExitCode:     out.ExitCode,
		Status:       status,
		OutputDir:    outputDir,
		Profiling:    buildExecutionProfiling(out, outputDir),
	}
}

func buildExecutionProfiling(out nix.CmdOutput, outputDir string) *runlog.Profiling {
	profiling := &runlog.Profiling{
		CapturedIO: &runlog.CapturedIOProfile{
			StdoutBytes: len(out.Stdout),
			StderrBytes: len(out.Stderr),
		},
	}
	if out.Profile != nil {
		profiling.Resources = &runlog.ResourceProfile{
			PeakRSSBytes:   out.Profile.PeakRSSBytes,
			PeakCPUPercent: out.Profile.PeakCPUPercent,
		}
		if out.Profile.PeakGPUUtilPercent != nil {
			value := *out.Profile.PeakGPUUtilPercent
			profiling.Resources.PeakGPUUtilPercent = &value
		}
		if out.Profile.PeakGPUMemoryBytes != nil {
			value := *out.Profile.PeakGPUMemoryBytes
			profiling.Resources.PeakGPUMemoryBytes = &value
		}
	}
	if outputDir != "" {
		profiling.OutputDir = profileStoragePath(outputDir)
	}
	return profiling
}

func extractOutputDirArg(args []string) string {
	for idx, arg := range args {
		if arg == "--output-dir" && idx+1 < len(args) {
			return args[idx+1]
		}
	}
	return ""
}

func profileStoragePath(path string) *runlog.StorageProfile {
	profile := &runlog.StorageProfile{Path: path}
	info, err := os.Stat(path)
	if err != nil || !info.IsDir() {
		return profile
	}
	profile.Exists = true

	var fileCount int64
	var totalBytes int64
	_ = filepath.Walk(path, func(_ string, info os.FileInfo, err error) error {
		if err != nil || info == nil {
			return nil
		}
		if info.Mode().IsRegular() {
			fileCount++
			totalBytes += info.Size()
		}
		return nil
	})
	profile.FileCount = fileCount
	profile.Bytes = totalBytes
	return profile
}
