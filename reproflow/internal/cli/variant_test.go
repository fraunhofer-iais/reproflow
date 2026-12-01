package cli

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestMakeVariantCopiesBoundaryAndRefusesForeignDirs(t *testing.T) {
	src := t.TempDir()
	os.MkdirAll(filepath.Join(src, "src/pkg"), 0o755)
	os.WriteFile(filepath.Join(src, "src/pkg/main.x"), []byte("code"), 0o644)
	os.WriteFile(filepath.Join(src, "project.cfg"), []byte("deps"), 0o644)
	os.WriteFile(filepath.Join(src, "notes.txt"), []byte("not in the boundary"), 0o644)
	os.WriteFile(filepath.Join(src, "flake.nix"), []byte("{}"), 0o644)
	os.WriteFile(filepath.Join(src, "reproflow.spec.json"), []byte(`{"plugin": {"name": "rf-x"},
		"source": {"boundary_files": ["project.cfg", "src/pkg/main.x"]}, "nodes": {}}`), 0o644)

	out := filepath.Join(t.TempDir(), "v")
	if err := makeVariant(src, out, map[string]any{"dependencies": map[string]any{"a": "1"}}); err != nil {
		t.Fatal(err)
	}
	for _, f := range []string{"project.cfg", "src/pkg/main.x", "flake.nix", "reproflow.spec.json", variantMarker} {
		if _, err := os.Stat(filepath.Join(out, f)); err != nil {
			t.Errorf("missing %s: %v", f, err)
		}
	}
	if _, err := os.Stat(filepath.Join(out, "notes.txt")); err == nil {
		t.Error("copied a file outside the source boundary")
	}
	// A variant directory is replaced; any other non-empty directory is refused.
	if err := makeVariant(src, out, map[string]any{}); err != nil {
		t.Fatalf("replacing a variant: %v", err)
	}
	foreign := t.TempDir()
	os.WriteFile(filepath.Join(foreign, "keep.txt"), nil, 0o644)
	if err := makeVariant(src, foreign, map[string]any{}); err == nil || !strings.Contains(err.Error(), "not a variant") {
		t.Fatalf("expected refusal, got %v", err)
	}
}
