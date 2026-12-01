package spec

import (
	"encoding/json"
	"fmt"
	"regexp"
)

// HostRequirement is a host fact a node needs but can't pin with itself,
// e.g. a driver's user-space library that must match the host's kernel
// module. The plugin describes it completely (which library, how to read its
// version, what needs which version, what to tell the user); the core only
// finds the library, reads and compares the version, records the result and
// gives containers the host's devices. The core names no vendor or library.
type HostRequirement struct {
	Name string `json:"name"`
	// A shared library the node loads from the host (its wrapper finds it;
	// the core looks it up the same way: LD_LIBRARY_PATH, ldconfig, common dirs).
	Library string `json:"library,omitempty"`
	// "gpu": container runs get the host's GPUs.
	Device string `json:"device,omitempty"`
	// What in the node needs the requirement, for messages (e.g. "CUDA 12.6").
	NeededBy string `json:"needed_by,omitempty"`
	// Below MinVersion the node fails; from MinVersion to RecommendedVersion it
	// runs with limitations (the hint says which). Empty: not version-checked.
	MinVersion         string `json:"min_version,omitempty"`
	RecommendedVersion string `json:"recommended_version,omitempty"`
	// Where the host version is read from, tried in order; then the library's
	// file name (lib.so.<version>).
	VersionSources []VersionSource `json:"version_sources,omitempty"`
	// Plugin-supplied advice per outcome: missing | too_old | below_recommended.
	Hints map[string]string `json:"hints,omitempty"`
}

// VersionSource reads a version from a file or a command's output: the first
// capture group of Pattern.
type VersionSource struct {
	File    string   `json:"file,omitempty"`
	Command []string `json:"command,omitempty"`
	Pattern string   `json:"pattern"`
}

// Host requirement devices the core acts on.
const DeviceGPU = "gpu"

// UnmarshalJSON accepts the name-only form ("nvidia-driver") of older specs.
func (r *HostRequirement) UnmarshalJSON(data []byte) error {
	var name string
	if json.Unmarshal(data, &name) == nil {
		*r = HostRequirement{Name: name}
		return nil
	}
	type plain HostRequirement
	return json.Unmarshal(data, (*plain)(r))
}

// RequirementNames lists the requirements' names.
func RequirementNames(reqs []HostRequirement) []string {
	var names []string
	for _, r := range reqs {
		names = append(names, r.Name)
	}
	return names
}

// NeedsDevice reports whether any requirement asks for the device.
func (n Node) NeedsDevice(device string) bool {
	for _, r := range n.HostRequirements {
		if r.Device == device {
			return true
		}
	}
	return false
}

func validateHostRequirements(node string, v any) []string {
	list, ok := v.([]any)
	if !ok {
		return []string{fmt.Sprintf("nodes.%s.host_requirements must be a list", node)}
	}
	var problems []string
	for i, item := range list {
		where := fmt.Sprintf("nodes.%s.host_requirements[%d]", node, i)
		if s, ok := item.(string); ok {
			if s == "" {
				problems = append(problems, where+" must not be empty")
			}
			continue
		}
		r, ok := item.(map[string]any)
		if !ok {
			problems = append(problems, where+" must be a name or an object {name, library, device, needed_by, min_version, ...}")
			continue
		}
		if s, _ := r["name"].(string); s == "" {
			problems = append(problems, where+".name must be a non-empty string")
		}
		if d, present := r["device"]; present && d != DeviceGPU {
			problems = append(problems, fmt.Sprintf("%s.device must be %q (got %v)", where, DeviceGPU, d))
		}
		for _, key := range []string{"min_version", "recommended_version"} {
			if raw, present := r[key]; present {
				if s, ok := raw.(string); !ok || !dottedVersion.MatchString(s) {
					problems = append(problems, fmt.Sprintf("%s.%s must be a version like \"525.60.13\" (got %v)", where, key, raw))
				}
			}
		}
		if _, present := r["recommended_version"]; present {
			if _, hasMin := r["min_version"]; !hasMin {
				problems = append(problems, where+": recommended_version needs min_version")
			}
		}
		sources, _ := r["version_sources"].([]any)
		for j, src := range sources {
			sw := fmt.Sprintf("%s.version_sources[%d]", where, j)
			s, ok := src.(map[string]any)
			if !ok {
				problems = append(problems, sw+" must be an object {file|command, pattern}")
				continue
			}
			_, hasFile := s["file"].(string)
			_, hasCmd := s["command"].([]any)
			if hasFile == hasCmd {
				problems = append(problems, sw+" needs exactly one of 'file' or 'command'")
			}
			pattern, _ := s["pattern"].(string)
			if re, err := regexp.Compile(pattern); pattern == "" || err != nil || re.NumSubexp() < 1 {
				problems = append(problems, sw+".pattern must be a regular expression with a capture group for the version")
			}
		}
	}
	return problems
}
