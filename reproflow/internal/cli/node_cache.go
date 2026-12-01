package cli

// The cache directory of a compiled node (its XDG_CACHE_HOME).
//
// Libraries cache what they derive (Hugging Face datasets' Arrow files,
// compiled Triton kernels, matplotlib's font list) and reuse it in later runs.
// A node gets its own cache per environment: code changes keep it, a different
// lock, interpreter or nixpkgs gets a new one, so nothing derived from another
// environment is reused. The runlog records whether a run started cold or
// warm; `--cold` runs with an empty, temporary cache, which tests that the
// cache doesn't change the results.

import (
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"

	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

// Where `sail` mounts the node's cache in the container.
const containerNodeCache = "/rf-cache"

// environmentKey identifies a spec's environment (the plugin's opaque environment object).
func environmentKey(s *spec.Spec) string {
	sum := sha256.Sum256([]byte(spec.CanonicalJSON(s.Raw["environment"])))
	return hex.EncodeToString(sum[:])[:12]
}

// prepareNodeCache returns the node's cache directory (created) and what the
// runlog records about it. cold: a new temporary directory; remove it after the run.
func prepareNodeCache(flakeRef string, s *spec.Spec, node string, cold bool) (string, *runlog.NodeCache, error) {
	key := environmentKey(s)
	if cold {
		dir, err := os.MkdirTemp("", "reproflow-cold-cache-")
		if err != nil {
			return "", nil, err
		}
		return dir, &runlog.NodeCache{Path: dir, EnvironmentKey: key, State: "cold", Requested: "--cold"}, nil
	}
	dir := filepath.Join(cacheDir(), "nodes", projectKey(flakeRef), node+"-"+key)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", nil, err
	}
	return dir, describeCache(dir, key), nil
}

// describeCache records a cache directory and whether it holds anything (warm).
func describeCache(dir, key string) *runlog.NodeCache {
	rec := &runlog.NodeCache{Path: dir, EnvironmentKey: key, State: "cold"}
	_ = filepath.WalkDir(dir, func(_ string, d os.DirEntry, err error) error {
		if err == nil && !d.IsDir() {
			rec.Files++
			if info, err := d.Info(); err == nil {
				rec.Bytes += info.Size()
			}
		}
		return nil
	})
	if rec.Files > 0 {
		rec.State = "warm"
	}
	return rec
}

// containerReachable reports whether the container runtime can mount dir: its
// daemon runs as root, which network file systems often map to nobody, so every
// directory on the way must be searchable by others (~/.cache usually isn't).
func containerReachable(dir string) bool {
	for p := filepath.Clean(dir); ; p = filepath.Dir(p) {
		info, err := os.Stat(p)
		if err != nil || info.Mode().Perm()&0o001 == 0 {
			return false
		}
		if p == filepath.Dir(p) {
			return true
		}
	}
}

// containerCacheDir returns dir if the container runtime can mount it, else a
// directory under the run's output folder (which it mounts already).
func containerCacheDir(dir, outDir, name string) string {
	if containerReachable(dir) {
		return dir
	}
	alt := filepath.Join(outDir, ".reproflow", name)
	if err := os.MkdirAll(alt, 0o755); err != nil {
		return dir
	}
	logf("%s isn't reachable for the container runtime (a directory on the way is private): using %s", dir, alt)
	return alt
}
