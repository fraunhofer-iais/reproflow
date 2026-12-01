package cli

// Where reproflow keeps runlogs and caches: outside the project's worktree by
// default, so running a node never touches the project's files.
//
// Runlogs, in order of precedence:
//   --runlog-out FILE                    (per run)
//   $RF_RUNLOG_DIR/<project-key>/        (per user/machine)
//   runlog_dir from reproflow.spec.json  (per project, relative to the project)
//   $XDG_STATE_HOME/reproflow/runs/<project-key>/   (default; ~/.local/state/…)
// Caches: $XDG_CACHE_HOME/reproflow/ (default ~/.cache/reproflow/).

import (
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

func xdgDir(envVar, fallback string) string {
	if v := os.Getenv(envVar); v != "" {
		return v
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return filepath.Join(os.TempDir(), "reproflow-"+fallback)
	}
	return filepath.Join(home, fallback)
}

func stateDir() string { return filepath.Join(xdgDir("XDG_STATE_HOME", ".local/state"), "reproflow") }
func cacheDir() string { return filepath.Join(xdgDir("XDG_CACHE_HOME", ".cache"), "reproflow") }

var unsafeKeyChars = regexp.MustCompile(`[^A-Za-z0-9._-]+`)

// projectKey names a project's runlog directory: readable and unique per path.
func projectKey(flakeRef string) string {
	base := flakeRef
	if idx := strings.IndexRune(base, '#'); idx >= 0 {
		base = base[:idx]
	}
	if dir := detectLocalFlakePath(flakeRef); dir != "" {
		base = dir
	}
	sum := sha256.Sum256([]byte(base))
	name := unsafeKeyChars.ReplaceAllString(filepath.Base(strings.TrimRight(base, "/")), "_")
	return name + "-" + hex.EncodeToString(sum[:])[:8]
}

// runlogDirFor returns the runlog directory of the project a flake ref points to.
func runlogDirFor(flakeRef string) string {
	if root := os.Getenv("RF_RUNLOG_DIR"); root != "" {
		return filepath.Join(root, projectKey(flakeRef))
	}
	if dir := detectLocalFlakePath(flakeRef); dir != "" {
		if s, err := spec.Load(dir); err == nil && s.RunlogDir != "" {
			if filepath.IsAbs(s.RunlogDir) {
				return s.RunlogDir
			}
			return filepath.Join(dir, s.RunlogDir)
		}
	}
	return filepath.Join(stateDir(), "runs", projectKey(flakeRef))
}

// defaultRunLogPath returns a new runlog path for a run of flakeRef.
func defaultRunLogPath(flakeRef string) (string, error) {
	dir := runlogDirFor(flakeRef)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", err
	}
	return filepath.Join(dir, runlog.DefaultRunLogFilename()), nil
}
