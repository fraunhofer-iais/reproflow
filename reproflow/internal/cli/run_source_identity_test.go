package cli

import (
	"crypto/sha256"
	"encoding/hex"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"reproflow/internal/nix"
)

func requireGit(t *testing.T) {
	t.Helper()
	if _, err := exec.LookPath("git"); err != nil {
		t.Skip("git not available in test environment")
	}
}

// requireNix skips when `nix hash path` can't run (no nix on PATH, e.g. the CI Go job or
// the Nix build sandbox).
func requireNix(t *testing.T) {
	t.Helper()
	if _, err := exec.LookPath("nix"); err != nil {
		t.Skip("nix not available in test environment")
	}
	if err := exec.Command("nix", "--extra-experimental-features", "nix-command", "hash", "path", t.TempDir()).Run(); err != nil {
		t.Skipf("nix hash path doesn't work in test environment: %v", err)
	}
}

func git(t *testing.T, repo string, args ...string) string {
	t.Helper()
	cmd := exec.Command("git", append([]string{"-C", repo}, args...)...)
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("git %v failed: %v\n%s", args, err, string(out))
	}
	return strings.TrimSpace(string(out))
}

func TestHashLocalFlakePathGitModeReturnsGitIdentity(t *testing.T) {
	requireGit(t)
	repo := t.TempDir()
	if err := os.WriteFile(filepath.Join(repo, "flake.nix"), []byte("{ }"), 0o644); err != nil {
		t.Fatal(err)
	}

	git(t, repo, "init")
	git(t, repo, "config", "user.email", "dev@example.com")
	git(t, repo, "config", "user.name", "Dev")
	git(t, repo, "add", "flake.nix")
	rev := git(t, repo, "commit", "-m", "init")
	_ = rev

	contentHash, sourceIdentity := hashLocalFlakePath(nix.Mode("nix"), repo, "git")
	if contentHash != "" {
		t.Fatalf("expected empty content hash in git mode, got %q", contentHash)
	}
	if !strings.HasPrefix(sourceIdentity, "git:") {
		t.Fatalf("expected git identity, got %q", sourceIdentity)
	}
}

func TestHashLocalFlakePathContentModeReturnsContentHash(t *testing.T) {
	requireGit(t)
	requireNix(t)
	repo := t.TempDir()
	if err := os.WriteFile(filepath.Join(repo, "flake.nix"), []byte("{ }"), 0o644); err != nil {
		t.Fatal(err)
	}

	git(t, repo, "init")
	git(t, repo, "config", "user.email", "dev@example.com")
	git(t, repo, "config", "user.name", "Dev")
	git(t, repo, "add", "flake.nix")
	git(t, repo, "commit", "-m", "init")

	contentHash, sourceIdentity := hashLocalFlakePath(nix.Mode("nix"), repo, "content")
	if contentHash == "" {
		t.Fatal("expected content hash in content mode")
	}
	if sourceIdentity != "" {
		t.Fatalf("expected empty source identity in content mode, got %q", sourceIdentity)
	}
}

func TestGitTreeIdentityMarksDirtyTrackedChanges(t *testing.T) {
	requireGit(t)
	repo := t.TempDir()
	flakePath := filepath.Join(repo, "flake.nix")
	if err := os.WriteFile(flakePath, []byte("{ }"), 0o644); err != nil {
		t.Fatal(err)
	}

	git(t, repo, "init")
	git(t, repo, "config", "user.email", "dev@example.com")
	git(t, repo, "config", "user.name", "Dev")
	git(t, repo, "add", "flake.nix")
	git(t, repo, "commit", "-m", "init")

	if err := os.WriteFile(flakePath, []byte("{ updated = true; }"), 0o644); err != nil {
		t.Fatal(err)
	}

	identity := gitTreeIdentity(repo)
	if !strings.Contains(identity, "-dirty-") {
		t.Fatalf("expected dirty git identity, got %q", identity)
	}
	if again := gitTreeIdentity(repo); again != identity {
		t.Fatalf("the same uncommitted state must give the same identity: %q vs %q", identity, again)
	}

	// A different uncommitted state must not share the identity.
	if err := os.WriteFile(flakePath, []byte("{ updated = false; }"), 0o644); err != nil {
		t.Fatal(err)
	}
	if other := gitTreeIdentity(repo); other == identity || !strings.Contains(other, "-dirty-") {
		t.Fatalf("different uncommitted changes must give a different identity: %q vs %q", identity, other)
	}
}

func TestDirtyStateIsScopedToTheProjectDirectory(t *testing.T) {
	requireGit(t)
	repo := t.TempDir()
	project := filepath.Join(repo, "projects", "a")
	os.MkdirAll(project, 0o755)
	os.WriteFile(filepath.Join(project, "flake.nix"), []byte("{ }"), 0o644)
	os.WriteFile(filepath.Join(repo, "other.txt"), []byte("x"), 0o644)
	git(t, repo, "init")
	git(t, repo, "config", "user.email", "dev@example.com")
	git(t, repo, "config", "user.name", "Dev")
	git(t, repo, "add", "-A")
	git(t, repo, "commit", "-m", "init")

	// An edit elsewhere in the monorepo does not make this project dirty.
	os.WriteFile(filepath.Join(repo, "other.txt"), []byte("changed"), 0o644)
	if id := gitTreeIdentity(project); strings.Contains(id, "dirty") {
		t.Fatalf("edits outside the project must not count, got %q", id)
	}
	os.WriteFile(filepath.Join(project, "flake.nix"), []byte("{ a = 1; }"), 0o644)
	files, err := dirtyFiles(project)
	if err != nil || len(files) != 1 || !strings.HasSuffix(files[0], "flake.nix") {
		t.Fatalf("dirty files = %v %v", files, err)
	}
}

func TestHostLibraryBridgeAddsDeclaredLibraryDir(t *testing.T) {
	host := t.TempDir()
	driverDir := filepath.Join(host, "driver")
	if err := os.MkdirAll(driverDir, 0o755); err != nil {
		t.Fatal(err)
	}
	driverLib := filepath.Join(driverDir, "libexample.so.1")
	if err := os.WriteFile(driverLib, []byte("stub"), 0o644); err != nil {
		t.Fatal(err)
	}

	runtimeEnv := map[string]string{
		"LD_LIBRARY_PATH": "/nix/store/base/lib",
		HostLibrariesKey:  "libexample.so.1",
	}
	out, adapter := applyHostLibraryBridge(runtimeEnv, map[string]string{
		"LD_LIBRARY_PATH": driverDir,
	}, "repro")

	if !adapter.Applied {
		t.Fatalf("expected adapter to apply, got %#v", adapter)
	}
	if !strings.Contains(out["LD_LIBRARY_PATH"], driverDir) {
		t.Fatalf("expected LD_LIBRARY_PATH to include %q, got %q", driverDir, out["LD_LIBRARY_PATH"])
	}
}

func TestHostLibraryBridgeSkipsOutsideReproMode(t *testing.T) {
	runtimeEnv := map[string]string{
		"LD_LIBRARY_PATH": "/nix/store/base/lib",
		HostLibrariesKey:  "libexample.so.1",
	}
	out, adapter := applyHostLibraryBridge(runtimeEnv, map[string]string{
		"LD_LIBRARY_PATH": "/usr/lib/x86_64-linux-gnu",
	}, "inherit")

	if adapter.Applied {
		t.Fatalf("expected adapter to skip in inherit mode, got %#v", adapter)
	}
	if out["LD_LIBRARY_PATH"] != "/nix/store/base/lib" {
		t.Fatalf("expected LD_LIBRARY_PATH to remain unchanged, got %q", out["LD_LIBRARY_PATH"])
	}
}

// Nothing declared: no library is bridged, whatever the host has.
func TestHostLibraryBridgeNeedsDeclaration(t *testing.T) {
	runtimeEnv := map[string]string{"LD_LIBRARY_PATH": "/nix/store/base/lib"}
	out, adapter := applyHostLibraryBridge(runtimeEnv, map[string]string{"LD_LIBRARY_PATH": t.TempDir()}, "repro")
	if adapter.Name != "" || out["LD_LIBRARY_PATH"] != "/nix/store/base/lib" {
		t.Fatalf("expected no bridge without %s, got %#v %q", HostLibrariesKey, adapter, out["LD_LIBRARY_PATH"])
	}
}

func TestExecutorInfoForPathHashesBinary(t *testing.T) {
	tmp := filepath.Join(t.TempDir(), "reproflow-bin")
	content := []byte("#!/bin/sh\necho reproflow\n")
	if err := os.WriteFile(tmp, content, 0o755); err != nil {
		t.Fatal(err)
	}

	info := executorInfoForPath("reproflow", tmp)
	if info == nil {
		t.Fatal("expected executor info")
	}
	if info.Path != tmp {
		t.Fatalf("expected path %q, got %q", tmp, info.Path)
	}
	sum := sha256.Sum256(content)
	want := "sha256-" + hex.EncodeToString(sum[:])
	if info.Hash != want {
		t.Fatalf("expected hash %q, got %q", want, info.Hash)
	}
}
