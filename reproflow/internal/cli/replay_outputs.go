package cli

// `--outputs-to DIR` for replays: the replay writes its outputs under DIR
// instead of over the original run's, so both stay and can be compared. Each
// output bound to a CLI argument or an env variable gets that value moved under
// DIR (its path relative to the working directory, or its base name); outputs
// at a path fixed in the code can't be moved. State isn't moved: replays start
// it with --restore-state, which keeps the current state aside.

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"reproflow/internal/spec"
)

// redirectOutputs returns the args and env options with the node's outputs
// moved under dir, and warnings for outputs it can't move.
func redirectOutputs(node spec.Node, args []string, options map[string]string, dir, cwd string) ([]string, map[string]string, []string, error) {
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return nil, nil, nil, err
	}
	reads := map[string]bool{}
	for _, n := range node.Inputs {
		reads[n] = true
	}
	moved := func(v string) string {
		rel := v
		if filepath.IsAbs(v) {
			if r, err := filepath.Rel(cwd, v); err == nil && !strings.HasPrefix(r, "..") {
				rel = r
			} else {
				rel = filepath.Base(v)
			}
		}
		return filepath.Join(dir, filepath.Clean(rel))
	}
	args = append([]string{}, args...)
	options = mergeEnv(options, nil)
	var warnings []string
	done := map[string]bool{} // several outputs can share one flag (e.g. --out-dir)
	for _, name := range node.Outputs {
		b, ok := node.Bindings[name]
		if !ok || reads[name] {
			continue
		}
		switch {
		case b.Arg != "":
			if done["arg:"+b.Arg] {
				continue
			}
			done["arg:"+b.Arg] = true
			found := false
			for i, a := range args {
				if a == b.Arg && i+1 < len(args) {
					args[i+1], found = moved(args[i+1]), true
				} else if strings.HasPrefix(a, b.Arg+"=") {
					args[i], found = b.Arg+"="+moved(strings.TrimPrefix(a, b.Arg+"=")), true
				}
			}
			if !found && b.Default != "" {
				args = append(args, b.Arg, moved(b.Default))
				found = true
			}
			if !found {
				warnings = append(warnings, fmt.Sprintf("output %s: %s is not set and has no default, not moved", name, b.Arg))
			}
		case b.Env != "":
			if done["env:"+b.Env] {
				continue
			}
			done["env:"+b.Env] = true
			v, ok := options[b.Env]
			if !ok {
				v = b.Default
			}
			if v == "" {
				warnings = append(warnings, fmt.Sprintf("output %s: %s is not set and has no default, not moved", name, b.Env))
				continue
			}
			options[b.Env] = moved(v)
		default:
			warnings = append(warnings, fmt.Sprintf("output %s: at a path fixed in the code (%s), not moved: the replay overwrites it", name, b.Path))
		}
	}
	return args, options, warnings, nil
}
