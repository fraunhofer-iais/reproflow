package cli

// `--commit`: commit exactly the files a reproflow operation produced or used,
// never other changes in the working tree.

import (
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"reproflow/internal/spec"
)

// commitPaths stages and commits paths (relative to dir) that exist, leaving
// anything else staged or modified untouched. It reports what it committed.
func commitPaths(dir string, paths []string, message string) error {
	if _, code := gitRun(dir, "rev-parse", "--git-dir"); code != 0 {
		return fmt.Errorf("--commit: %s is not in a git repository", dir)
	}
	var existing []string
	for _, p := range paths {
		if _, err := os.Stat(filepath.Join(dir, p)); err == nil {
			existing = append(existing, p)
		}
	}
	if out, code := gitRun(dir, append([]string{"add", "--"}, existing...)...); code != 0 {
		return fmt.Errorf("--commit: git add failed: %s", out)
	}
	if _, code := gitRun(dir, append([]string{"diff", "--cached", "--quiet", "--"}, existing...)...); code == 0 {
		fmt.Println("  --commit: nothing to commit, the files are unchanged since the last commit")
		return nil
	}
	if out, code := gitRun(dir, append([]string{"commit", "-q", "-m", message, "--"}, existing...)...); code != 0 {
		return fmt.Errorf("--commit: git commit failed: %s", out)
	}
	head, _ := gitRun(dir, "rev-parse", "--short", "HEAD")
	fmt.Printf("  committed %s: %s  (%s)\n", strings.TrimSpace(head), message, strings.Join(existing, ", "))
	return nil
}

// commitCompiled commits the derived files together with the authored inputs
// they were derived from (the spec's inputs and registered addons), so the
// commit is self-consistent. Other uncommitted source changes are reported.
func commitCompiled(dir string, s *spec.Spec, message string) error {
	paths := []string{spec.FileName, "flake.nix", "flake.lock"}
	for name := range s.Inputs {
		paths = append(paths, name)
	}
	for _, a := range s.Addons {
		if a.Path != "" {
			paths = append(paths, a.Path)
		}
	}
	sort.Strings(paths[3:])
	if message == "" {
		message = fmt.Sprintf("reproflow compile: %s %s (spec %s)", s.Project.Name, s.Project.Version, s.SpecDigest[:12])
	}
	if err := commitPaths(dir, paths, message); err != nil {
		return err
	}
	if left, _ := gitRun(dir, append([]string{"status", "--porcelain", "--"}, s.Source.BoundaryFiles...)...); strings.TrimSpace(left) != "" {
		fmt.Printf("  not committed (source changes are yours to commit; runs record them as dirty):\n%s\n", indent(strings.TrimRight(left, "\n"), "    "))
	}
	return nil
}

func indent(s, prefix string) string {
	return prefix + strings.ReplaceAll(s, "\n", "\n"+prefix)
}
