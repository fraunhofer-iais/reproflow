package cli

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestUndeclaredWrites(t *testing.T) {
	root := t.TempDir()
	write := func(rel, content string) {
		p := filepath.Join(root, rel)
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte(content), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	write("src/main.py", "x")
	write("data/notes.db", "a")
	before, ok := scanTree(root)
	if !ok {
		t.Fatal("scan limit")
	}
	write("data/notes.db", "ab")        // declared state: fine
	write("out/metrics.json", "{}")     // declared output: fine
	write("chroma_db/index.bin", "123") // undeclared, new
	write("chroma_db/meta.sqlite", "4")
	write("src/main.py", "changed") // undeclared, changed
	got := undeclaredWrites(root, before, []string{filepath.Join(root, "data/notes.db"), filepath.Join(root, "out")})
	want := []string{"./chroma_db/ (new, 2 files, 4 B)", "./src/ (changed, 1 files, 7 B)"}
	if strings.Join(got, "|") != strings.Join(want, "|") {
		t.Fatalf("got %q, want %q", got, want)
	}
}
