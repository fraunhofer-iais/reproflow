package cli

// Undeclared writes: files a run creates or changes in its working directory
// outside the artifacts it declares, e.g. a vector database or a cache that a
// later run would read back. They are state nobody records; the run warns
// about them (grouped by top-level directory) so they can be declared.

import (
	"fmt"
	"io/fs"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// Scanning stops beyond this many files (the check is skipped, not slow).
const undeclaredScanLimit = 100000

type fileStamp struct {
	size int64
	mod  time.Time
}

// scanTree stamps every file under root (not following links, skipping .git).
// ok is false if root has more files than the limit.
func scanTree(root string) (map[string]fileStamp, bool) {
	files := map[string]fileStamp{}
	ok := true
	_ = filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if d.IsDir() && d.Name() == ".git" {
			return filepath.SkipDir
		}
		if !d.Type().IsRegular() {
			return nil
		}
		if len(files) >= undeclaredScanLimit {
			ok = false
			return filepath.SkipAll
		}
		if info, err := d.Info(); err == nil {
			files[path] = fileStamp{info.Size(), info.ModTime()}
		}
		return nil
	})
	return files, ok
}

// undeclaredWrites compares root with its scan from before the run. Paths
// under declared (the run's resolved artifact paths) don't count.
func undeclaredWrites(root string, before map[string]fileStamp, declared []string) []string {
	after, _ := scanTree(root)
	type group struct {
		files int
		bytes int64
		isNew bool
	}
	groups := map[string]*group{}
	for path, st := range after {
		if old, ok := before[path]; ok && old == st {
			continue
		}
		if underAny(path, declared) {
			continue
		}
		rel, err := filepath.Rel(root, path)
		if err != nil {
			continue
		}
		top := strings.SplitN(filepath.ToSlash(rel), "/", 2)[0]
		if top != filepath.ToSlash(rel) {
			top += "/"
		}
		g := groups[top]
		if g == nil {
			g = &group{isNew: true}
			groups[top] = g
		}
		g.files++
		g.bytes += st.size
		if _, existed := before[path]; existed {
			g.isNew = false
		}
	}
	var out []string
	for top, g := range groups {
		what := "changed"
		if g.isNew {
			what = "new"
		}
		out = append(out, fmt.Sprintf("./%s (%s, %d files, %s)", top, what, g.files, humanBytes(g.bytes)))
	}
	sort.Strings(out)
	return out
}

func underAny(path string, prefixes []string) bool {
	for _, p := range prefixes {
		if p == "" {
			continue
		}
		if path == p || strings.HasPrefix(path, strings.TrimRight(p, "/")+"/") {
			return true
		}
	}
	return false
}

func humanBytes(n int64) string {
	f := float64(n)
	for _, unit := range []string{"B", "KB", "MB", "GB"} {
		if f < 1000 || unit == "GB" {
			if unit == "B" {
				return fmt.Sprintf("%d B", n)
			}
			return fmt.Sprintf("%.1f %s", f, unit)
		}
		f /= 1000
	}
	return ""
}
