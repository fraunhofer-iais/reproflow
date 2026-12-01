package cli

import (
	"crypto/sha256"
	"encoding/hex"
	"os"
	"os/exec"
	"path/filepath"
	"testing"

	"reproflow/internal/spec"
)

func TestStaleInputs(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "pyproject.toml"), []byte("a"), 0o644); err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256([]byte("a"))
	s := &spec.Spec{Raw: map[string]any{"inputs": map[string]any{
		"pyproject.toml": hex.EncodeToString(sum[:]), "uv.lock": "00"}}}
	got := staleInputs(dir, s)
	if len(got) != 1 || got[0] != "uv.lock (missing)" {
		t.Fatalf("got %v", got)
	}
	_ = os.WriteFile(filepath.Join(dir, "pyproject.toml"), []byte("b"), 0o644)
	if got := staleInputs(dir, s); len(got) != 2 || got[0] != "pyproject.toml" {
		t.Fatalf("a changed file: got %v", got)
	}
}

func TestUntrackedSources(t *testing.T) {
	if _, err := exec.LookPath("git"); err != nil {
		t.Skip("no git")
	}
	dir := t.TempDir()
	run := func(args ...string) {
		cmd := exec.Command("git", append([]string{"-C", dir, "-c", "user.email=t@example.com", "-c", "user.name=t"}, args...)...)
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v %s", args, err, out)
		}
	}
	_ = os.MkdirAll(filepath.Join(dir, "src", "pkg"), 0o755)
	_ = os.WriteFile(filepath.Join(dir, "src", "pkg", "a.py"), []byte("x"), 0o644)
	run("init", "-q")
	run("add", "-A")
	run("commit", "-qm", "c")
	if got := untrackedSources(dir, []string{"src"}); len(got) != 0 {
		t.Fatalf("all tracked: got %v", got)
	}
	_ = os.WriteFile(filepath.Join(dir, "src", "pkg", "b.py"), []byte("y"), 0o644)
	_ = os.WriteFile(filepath.Join(dir, "notes.txt"), []byte("outside the roots"), 0o644)
	if got := untrackedSources(dir, []string{"src"}); len(got) != 1 || got[0] != "src/pkg/b.py" {
		t.Fatalf("got %v", got)
	}
}
