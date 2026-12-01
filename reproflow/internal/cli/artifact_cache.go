package cli

import (
	"os"
	"path/filepath"

	"reproflow/internal/spec"
)

// Where `sail` mounts the host's artifact cache in the container.
const containerArtifactCache = "/rf-artifact-cache"

// artifactCacheFor returns the host's cache of remote artifacts kept out of
// the Nix store (created if needed) when the node reads any, else "". The
// node's wrapper fetches and verifies them there; the default is the wrapper's.
func artifactCacheFor(s *spec.Spec, node string) string {
	cached := false
	for _, name := range s.Nodes[node].Inputs {
		if src := s.Artifacts[name].Source; src != nil && !src.Store {
			cached = true
		}
	}
	if !cached {
		return ""
	}
	dir := os.Getenv("RF_ARTIFACT_CACHE")
	if dir == "" {
		base := os.Getenv("XDG_CACHE_HOME")
		if base == "" {
			home, err := os.UserHomeDir()
			if err != nil {
				return ""
			}
			base = filepath.Join(home, ".cache")
		}
		dir = filepath.Join(base, "reproflow", "artifacts")
	}
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return ""
	}
	return dir
}
