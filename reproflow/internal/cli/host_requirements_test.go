package cli

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"reproflow/internal/spec"
)

func TestCompareVersions(t *testing.T) {
	cases := []struct {
		a, b string
		want int
	}{
		{"525.60.13", "530.30.02", -1},
		{"580.196.07", "525.60.13", 1},
		{"570.26", "570.26.0", 0},
		{"535.54.03", "535.54.3", 0},
		{"550.100", "550.54.14", 1},
	}
	for _, c := range cases {
		if got := compareVersions(c.a, c.b); got != c.want {
			t.Errorf("compareVersions(%q, %q) = %d, want %d", c.a, c.b, got, c.want)
		}
	}
}

// A requirement the core knows nothing about: version from a file the test writes.
func testRequirement(t *testing.T, hostVersion string) spec.HostRequirement {
	file := filepath.Join(t.TempDir(), "version")
	if hostVersion != "" {
		os.WriteFile(file, []byte("Example driver v"+hostVersion+" (build 7)\n"), 0o644)
	}
	return spec.HostRequirement{
		Name: "example-driver", NeededBy: "Runtime 3.1", MinVersion: "525.60.13", RecommendedVersion: "530.30.02",
		VersionSources: []spec.VersionSource{{File: file, Pattern: `driver v([0-9.]+) `}},
		Hints:          map[string]string{"too_old": "update it", "missing": "check on the device host"},
	}
}

func TestRequirementFindings(t *testing.T) {
	cases := []struct{ host, level, contains string }{
		{"", "INFO", "not on this host (Runtime 3.1 needs example-driver >= 525.60.13); check on the device host"},
		{"470.256.02", "WARN", "too old: Runtime 3.1 needs example-driver >= 525.60.13; update it"},
		{"525.85.12", "INFO", "below the recommended 530.30.02"},
		{"580.196.07", "OK", "example-driver 580.196.07 fits"},
	}
	for _, c := range cases {
		req := testRequirement(t, c.host)
		s := &spec.Spec{
			Nodes: map[string]spec.Node{
				"train": {HostRequirements: []spec.HostRequirement{req}},
				"eval":  {HostRequirements: []spec.HostRequirement{req}},
				"plot":  {HostRequirements: []spec.HostRequirement{{Name: "opaque"}}},
			},
			NodeOrder: []string{"train", "eval", "plot"},
		}
		got := requirementFindings(s, map[string]string{})
		if len(got) != 1 {
			t.Fatalf("host %q: want one finding for both nodes, got %v", c.host, got)
		}
		if got[0].Level != c.level || !strings.Contains(got[0].Msg, c.contains) || !strings.Contains(got[0].Where, "train, eval") {
			t.Errorf("host %q: got %+v, want level %s containing %q", c.host, got[0], c.level, c.contains)
		}
	}
}

func TestDetectHostVersionFromLibraryName(t *testing.T) {
	dir := t.TempDir()
	os.WriteFile(filepath.Join(dir, "libexample.so.1"), nil, 0o644)
	os.WriteFile(filepath.Join(dir, "libexample.so.580.95.05"), nil, 0o644)
	v, src := detectHostVersion(spec.HostRequirement{Name: "x", Library: "libexample.so.1"}, map[string]string{"LD_LIBRARY_PATH": dir})
	if v != "580.95.05" || !strings.HasSuffix(src, "libexample.so.580.95.05") {
		t.Errorf("got %q from %q", v, src)
	}
}

// Specs of older plugins: the core translates nvidia_driver once, in spec/legacy.go.
func TestLegacyNvidiaPattern(t *testing.T) {
	for line, want := range map[string]string{
		"NVRM version: NVIDIA UNIX x86_64 Kernel Module  580.196.07  Wed Oct  7 19:57:28 UTC 2026\n":             "580.196.07",
		"NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  570.86.15  Release Build  (dvs-builder@U16)\n": "570.86.15",
	} {
		file := filepath.Join(t.TempDir(), "version")
		os.WriteFile(file, []byte(line), 0o644)
		s, err := spec.Parse([]byte(`{"nodes": {"n": {"run": "x", "host_requirements": ["nvidia-driver"],
			"nvidia_driver": {"cuda": "12.1", "min_version": "525.60.13"}}}}`))
		if err != nil {
			t.Fatal(err)
		}
		req := s.Nodes["n"].HostRequirements[0]
		if req.Device != spec.DeviceGPU || req.NeededBy != "CUDA 12.1" || s.Nodes["n"].NvidiaDriver != nil {
			t.Fatalf("legacy requirement not translated: %+v", req)
		}
		req.VersionSources[0].File = file
		if v, _ := detectHostVersion(req, nil); v != want {
			t.Errorf("%q: got %v, want %s", line, v, want)
		}
	}
}
