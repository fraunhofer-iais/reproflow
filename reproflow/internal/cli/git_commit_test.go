package cli

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestCommitPathsOnlyCommitsGivenFiles(t *testing.T) {
	if _, err := exec.LookPath("git"); err != nil {
		t.Skip("git not available")
	}
	dir := t.TempDir()
	git := func(args ...string) string {
		cmd := exec.Command("git", append([]string{"-C", dir, "-c", "user.name=t", "-c", "user.email=t@example.com"}, args...)...)
		out, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatalf("git %v: %v %s", args, err, out)
		}
		return string(out)
	}
	git("init", "-q")
	git("config", "user.name", "t")
	git("config", "user.email", "t@example.com")
	for _, f := range []string{"flake.nix", "src.py", "other.txt"} {
		_ = os.WriteFile(filepath.Join(dir, f), []byte("1"), 0o644)
	}
	git("add", "other.txt") // staged by the user: must stay staged, not committed
	if err := commitPaths(dir, []string{"flake.nix", "missing.lock"}, "msg"); err != nil {
		t.Fatal(err)
	}
	if files := git("show", "--name-only", "--format=", "HEAD"); strings.TrimSpace(files) != "flake.nix" {
		t.Fatalf("committed %q, want only flake.nix", files)
	}
	if st := git("status", "--porcelain"); !strings.Contains(st, "A  other.txt") || !strings.Contains(st, "?? src.py") {
		t.Fatalf("other changes must be left alone, status:\n%s", st)
	}
	if err := commitPaths(dir, []string{"flake.nix"}, "again"); err != nil { // unchanged: no empty commit
		t.Fatal(err)
	}
	if n := strings.Count(git("log", "--oneline"), "\n"); n != 1 {
		t.Fatalf("want 1 commit, got %d", n)
	}
}
