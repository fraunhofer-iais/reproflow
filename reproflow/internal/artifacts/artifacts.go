// Package artifacts resolves where a node read or wrote its declared artifacts
// and fingerprints them, so runlogs can tell whether two runs produced the same data.
//
// Strategies (the artifact's "fingerprint" in the spec):
//
//	sha256          file bytes (a directory falls back to manifest)
//	canonical_json  the parsed JSON, canonically encoded: key order and whitespace don't matter
//	manifest        directory: (relative path, sha256) of every file
//	metadata        (relative path, size) of every file: cheap for large inputs, but weak
package artifacts

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"time"

	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

// Lookup returns the value of an environment variable as the node sees it.
type Lookup func(name string) (string, bool)

// Resolve returns the path a binding points to for a run with these app
// arguments, or ok=false if the arguments/env don't set it and there is no default.
func Resolve(b spec.IOBinding, args []string, env Lookup, cwd string) (path string, ok bool) {
	switch {
	case b.Arg != "":
		path, ok = argValue(args, b.Arg)
	case b.Env != "":
		path, ok = env(b.Env)
	default:
		path, ok = b.Path, b.Path != ""
	}
	if !ok || path == "" {
		if b.Default == "" {
			return "", false
		}
		path = b.Default
	}
	if b.File != "" {
		path = filepath.Join(path, b.File)
	}
	if !filepath.IsAbs(path) {
		path = filepath.Join(cwd, path)
	}
	return filepath.Clean(path), true
}

func argValue(args []string, flag string) (string, bool) {
	for i, a := range args {
		if a == flag && i+1 < len(args) {
			return args[i+1], true
		}
		if len(a) > len(flag) && a[:len(flag)+1] == flag+"=" {
			return a[len(flag)+1:], true
		}
	}
	return "", false
}

// Stamp identifies a file's state before a run, to detect outputs the run did not rewrite.
type Stamp struct {
	Exists  bool
	ModTime time.Time
	Size    int64
}

func StampOf(path string) Stamp {
	fi, err := os.Stat(path)
	if err != nil {
		return Stamp{}
	}
	return Stamp{Exists: true, ModTime: fi.ModTime(), Size: fi.Size()}
}

// External fingerprints that need more than Go (e.g. "sqlite": the project's
// pinned sqlite3), registered by the caller.
var External = map[string]func(path string, a spec.Artifact) (string, error){}

// Fingerprint fingerprints one artifact at path. Problems are reported in the
// record's status, never as an error: a run is recorded whatever its outputs.
func Fingerprint(role string, a spec.Artifact, b spec.IOBinding, path string) runlog.ArtifactRecord {
	rec := runlog.ArtifactRecord{Role: role, Kind: a.Kind, Binding: b.Describe(), Path: path, Strategy: a.Fingerprint}
	if rec.Strategy == "" {
		rec.Strategy = "sha256"
	}
	fi, err := os.Stat(path)
	if err != nil {
		rec.Status = "missing"
		return rec
	}
	if fi.IsDir() != (a.Kind == "dir") {
		want := "file"
		if a.Kind == "dir" {
			want = "directory"
		}
		rec.Status, rec.Error = "error", fmt.Sprintf("expected a %s", want)
		return rec
	}
	if fi.IsDir() && rec.Strategy != "metadata" {
		rec.Strategy = "manifest"
	}
	var value string
	switch rec.Strategy {
	case "sha256":
		value, err = fileSHA256(path)
		rec.Files, rec.Bytes = 1, fi.Size()
	case "canonical_json":
		value, err = canonicalJSON(path)
		rec.Files, rec.Bytes = 1, fi.Size()
	case "manifest", "metadata":
		value, rec.Files, rec.Bytes, err = manifest(path, rec.Strategy == "metadata")
	default:
		if fp, ok := External[rec.Strategy]; ok {
			value, err = fp(path, a)
			rec.Files, rec.Bytes = 1, fi.Size()
			break
		}
		err = fmt.Errorf("unknown fingerprint strategy %q", rec.Strategy)
	}
	if err != nil {
		rec.Status, rec.Error = "error", err.Error()
		return rec
	}
	rec.Status, rec.Fingerprint = "ok", value
	return rec
}

func fileSHA256(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return "sha256:" + hex.EncodeToString(h.Sum(nil)), nil
}

func sha256String(s string) string {
	sum := sha256.Sum256([]byte(s))
	return "sha256:" + hex.EncodeToString(sum[:])
}

func canonicalJSON(path string) (string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	var v any
	if err := dec.Decode(&v); err != nil {
		return "", fmt.Errorf("not valid JSON: %v", err)
	}
	return sha256String(spec.CanonicalJSON(v)), nil
}

// manifest hashes the sorted list of [relative path, sha256 or size] of all files below dir.
func manifest(dir string, metadataOnly bool) (string, int, int64, error) {
	var entries [][2]string
	var total int64
	err := filepath.WalkDir(dir, func(p string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		rel, _ := filepath.Rel(dir, p)
		fi, err := d.Info()
		if err != nil {
			return err
		}
		total += fi.Size()
		v := fmt.Sprint(fi.Size())
		if !metadataOnly {
			if v, err = fileSHA256(p); err != nil {
				return err
			}
		}
		entries = append(entries, [2]string{filepath.ToSlash(rel), v})
		return nil
	})
	if err != nil {
		return "", 0, 0, err
	}
	sort.Slice(entries, func(i, j int) bool { return entries[i][0] < entries[j][0] })
	list := make([]any, len(entries))
	for i, e := range entries {
		list[i] = []any{e[0], e[1]}
	}
	return sha256String(spec.CanonicalJSON(list)), len(entries), total, nil
}

// Compare reports, per artifact, whether a run reproduced the fingerprints of an
// earlier one: identical, differs, or not_comparable (missing or unfingerprinted on either side).
// comparable: fingerprinted at run time, or pinned (a remote input's digest).
func comparable(status string) bool { return status == "ok" || status == "pinned" }

func Compare(before, after map[string]runlog.ArtifactRecord) map[string]string {
	out := map[string]string{}
	for name, a := range after {
		b, ok := before[name]
		switch {
		case ok && a.Role == "state" && b.Role == "state" && a.Before != b.Before:
			out[name] = "different_start_state"
		case !ok || !comparable(a.Status) || !comparable(b.Status) || a.Strategy != b.Strategy:
			out[name] = "not_comparable"
		case a.Fingerprint == b.Fingerprint:
			out[name] = "identical"
		default:
			out[name] = "differs"
		}
	}
	return out
}
