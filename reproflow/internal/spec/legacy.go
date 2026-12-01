package spec

// Compatibility with specs written by older plugins (e.g. rf-py <= 0.0.3). They
// stated plugin knowledge in Python-/vendor-shaped fields the core had to
// interpret itself:
//
//   - nodes.<n>.nvidia_driver {cuda, min_version, recommended_version} and the
//     name-only host requirement "nvidia-driver";
//   - no profile.in_process_report: the core guessed it from the level name and
//     the "reproflow/runtime" addon;
//   - nodes.<n>.apply_profile instead of profile_applied_by.
//
// upgradeLegacy translates them once at parse time into the neutral fields, so
// the rest of the core never sees them. This file is the only place in the
// core that names a GPU vendor, a library or a profile level; delete it once
// no spec of an older plugin needs to run.

const (
	legacyNvidiaRequirement = "nvidia-driver"
	legacyRuntimeAddon      = "reproflow/runtime"
)

var legacyInProcessLevels = map[string]bool{"weak": true, "exact": true, "solid": true, "strong": true}

// legacyNvidiaDriver is what rf-py >= 0.6 states itself for the same node.
func legacyNvidiaDriver(d *DriverRequirement) HostRequirement {
	r := HostRequirement{
		Name:    legacyNvidiaRequirement,
		Library: "libcuda.so.1",
		Device:  DeviceGPU,
		VersionSources: []VersionSource{
			{File: "/proc/driver/nvidia/version", Pattern: `NVRM version:.*?\s([0-9]{3,}\.[0-9]+(?:\.[0-9]+)?)\s`},
			{Command: []string{"nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"}, Pattern: `^\s*([0-9]+(?:\.[0-9]+)+)`},
		},
	}
	if d != nil {
		r.NeededBy = "CUDA " + d.CUDA
		r.MinVersion, r.RecommendedVersion = d.MinVersion, d.RecommendedVersion
		r.Hints = map[string]string{
			"missing":           "nothing to check here; check on the GPU host",
			"too_old":           "CUDA calls fail here (frameworks fall back to the CPU). Update the driver or lock a build for an older CUDA",
			"below_recommended": "runs through CUDA minor version compatibility; JIT-compiling PTX for GPUs the binaries weren't built for needs the recommended version",
		}
	}
	return r
}

func upgradeLegacy(s *Spec, raw map[string]any) {
	rawNodes, _ := raw["nodes"].(map[string]any)
	for name, n := range s.Nodes {
		rawNode, _ := rawNodes[name].(map[string]any)
		for i, r := range n.HostRequirements {
			if r.Name == legacyNvidiaRequirement && r.Library == "" {
				n.HostRequirements[i] = legacyNvidiaDriver(n.NvidiaDriver)
			}
		}
		if n.NvidiaDriver != nil && !hasRequirement(n.HostRequirements, legacyNvidiaRequirement) {
			n.HostRequirements = append(n.HostRequirements, legacyNvidiaDriver(n.NvidiaDriver))
		}
		n.NvidiaDriver = nil
		if n.ProfileAppliedBy == "" {
			n.ProfileAppliedBy, _ = rawNode["apply_profile"].(string)
		}
		if n.Profile != nil && n.Profile.InProcessReport == nil {
			_, addon := s.Addons[legacyRuntimeAddon]
			expected := addon && legacyInProcessLevels[n.Profile.Level]
			n.Profile.InProcessReport = &expected
		}
		s.Nodes[name] = n
	}
}

func hasRequirement(reqs []HostRequirement, name string) bool {
	for _, r := range reqs {
		if r.Name == name {
			return true
		}
	}
	return false
}
