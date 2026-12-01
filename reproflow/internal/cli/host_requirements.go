package cli

// Host requirements: host facts a node needs but can't pin (e.g. a driver's
// user-space library that must match the host's kernel module).
//
// The plugin states each one completely in the spec (library, where its
// version is read from, the versions needed and why, advice per outcome).
// The core only looks the library up, reads and compares the version, and
// reports or records the result; it names no vendor and no library.

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"

	"reproflow/internal/plugin"
	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

// detectHostVersion returns the host's version of a requirement and where it
// was read from, or "" if the host doesn't have it.
func detectHostVersion(req spec.HostRequirement, hostEnv map[string]string) (string, string) {
	for _, src := range req.VersionSources {
		re, err := regexp.Compile(src.Pattern)
		if err != nil {
			continue
		}
		var text, from string
		switch {
		case src.File != "":
			data, err := os.ReadFile(src.File)
			if err != nil {
				continue
			}
			text, from = string(data), src.File
		case len(src.Command) > 0:
			if _, err := exec.LookPath(src.Command[0]); err != nil {
				continue
			}
			out, err := exec.Command(src.Command[0], src.Command[1:]...).Output()
			if err != nil {
				continue
			}
			text, from = string(out), src.Command[0]
		}
		if m := re.FindStringSubmatch(text); len(m) > 1 && dottedNumbers(m[1]) {
			return m[1], from
		}
	}
	if req.Library == "" {
		return "", ""
	}
	dir, _ := detectHostLibraryDir(req.Library, hostEnv)
	if dir == "" {
		return "", ""
	}
	// The library's full version is in its real file name: libfoo.so.1 -> libfoo.so.580.95.05.
	stem := req.Library
	if i := strings.Index(stem, ".so"); i >= 0 {
		stem = stem[:i+3]
	}
	matches, _ := filepath.Glob(filepath.Join(dir, stem+".*.*"))
	sort.Strings(matches)
	for i := len(matches) - 1; i >= 0; i-- {
		if v := strings.TrimPrefix(filepath.Base(matches[i]), stem+"."); dottedNumbers(v) {
			return v, matches[i]
		}
	}
	return "found", filepath.Join(dir, req.Library)
}

func dottedNumbers(s string) bool {
	if s == "" {
		return false
	}
	for _, p := range strings.Split(s, ".") {
		if _, err := strconv.Atoi(p); err != nil {
			return false
		}
	}
	return true
}

// compareVersions compares dotted numeric versions ("525.60.13" < "530.30.02").
func compareVersions(a, b string) int {
	pa, pb := strings.Split(a, "."), strings.Split(b, ".")
	for i := 0; i < len(pa) || i < len(pb); i++ {
		var x, y int
		if i < len(pa) {
			x, _ = strconv.Atoi(pa[i])
		}
		if i < len(pb) {
			y, _ = strconv.Atoi(pb[i])
		}
		if x != y {
			if x < y {
				return -1
			}
			return 1
		}
	}
	return 0
}

// requirementStatus: not_found | found (no version to compare) | too_old |
// below_recommended | ok.
func requirementStatus(host string, req spec.HostRequirement) string {
	switch {
	case host == "":
		return "not_found"
	case req.MinVersion == "" || !dottedNumbers(host):
		return "found"
	case compareVersions(host, req.MinVersion) < 0:
		return "too_old"
	case req.RecommendedVersion != "" && compareVersions(host, req.RecommendedVersion) < 0:
		return "below_recommended"
	default:
		return "ok"
	}
}

// requirementFindings compares the host with what the nodes need. They are
// warnings, not errors: the project may be compiled here and run on another host.
func requirementFindings(s *spec.Spec, hostEnv map[string]string) []plugin.Finding {
	type group struct {
		req   spec.HostRequirement
		nodes []string
	}
	var groups []*group
	byKey := map[string]*group{}
	for _, name := range s.NodeOrder {
		for _, req := range s.Nodes[name].HostRequirements {
			if req.Library == "" && len(req.VersionSources) == 0 {
				continue // nothing the core can check
			}
			k, _ := json.Marshal(req)
			g := byKey[string(k)]
			if g == nil {
				g = &group{req: req}
				byKey[string(k)] = g
				groups = append(groups, g)
			}
			g.nodes = append(g.nodes, name)
		}
	}
	var out []plugin.Finding
	for _, g := range groups {
		host, source := detectHostVersion(g.req, hostEnv)
		out = append(out, requirementFinding(g.req, host, source, g.nodes))
	}
	return out
}

func requirementFinding(req spec.HostRequirement, host, source string, nodes []string) plugin.Finding {
	f := plugin.Finding{Where: "host " + req.Name + " (nodes " + strings.Join(nodes, ", ") + ")"}
	need := req.Name
	if req.MinVersion != "" {
		need += " >= " + req.MinVersion
	}
	if req.NeededBy != "" {
		need = req.NeededBy + " needs " + need
	}
	withHint := func(msg, outcome string) string {
		if h := req.Hints[outcome]; h != "" {
			return msg + "; " + h
		}
		return msg
	}
	switch requirementStatus(host, req) {
	case "not_found":
		f.Level, f.Msg = "INFO", withHint("not on this host ("+need+")", "missing")
	case "found":
		f.Level, f.Msg = "OK", req.Name+" found ("+source+")"
	case "too_old":
		f.Level, f.Msg = "WARN", withHint("this host's "+req.Name+" "+host+" ("+source+") is too old: "+need, "too_old")
	case "below_recommended":
		f.Level, f.Msg = "INFO", withHint(req.Name+" "+host+" is below the recommended "+req.RecommendedVersion+" ("+need+")", "below_recommended")
	default:
		f.Level, f.Msg = "OK", req.Name+" "+host+" fits ("+need+")"
	}
	return f
}

// hostRequirementRecords is what a run records about the node's host
// requirements (nil for nodes without any).
func hostRequirementRecords(node spec.Node, hostEnv map[string]string) []runlog.HostRequirementCheck {
	var out []runlog.HostRequirementCheck
	for _, req := range node.HostRequirements {
		rec := runlog.HostRequirementCheck{Name: req.Name, NeededBy: req.NeededBy, MinVersion: req.MinVersion}
		if req.Library != "" || len(req.VersionSources) > 0 {
			rec.Version, rec.Source = detectHostVersion(req, hostEnv)
			rec.Status = requirementStatus(rec.Version, req)
		}
		out = append(out, rec)
	}
	return out
}
