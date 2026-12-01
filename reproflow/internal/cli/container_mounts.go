package cli

// What a container run (`reproflow sail`) mounts.
//
// The model: the container's workdir stands for the directory `sail` was
// started from (as a host run resolves paths against its working directory),
// so a relative path means the same in a host run and in a container run.
//
//   - the output directory: --out HOST[:CONTAINER], default ./out at
//     <workdir>/out (always mounted, read-write);
//   - every declared artifact the node reads or writes outside that directory:
//     an input as itself, read-only; a state or an output through its parent
//     directory, read-write (created on the host if missing);
//   - the caches (see sailFromSpec) and whatever --docker-arg adds.
//
// A path under the workdir maps to the same relative path under the starting
// directory; an absolute path elsewhere is mounted at the same path (with a
// warning for read-write mounts: a host directory outside the starting one).
//
// Writes elsewhere in the container's file system end with the container;
// sail reports them (lostWrites).

import (
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"reproflow/internal/runlog"
)

type containerMounts struct {
	baseDir   string
	workdir   string
	out       runlog.ContainerMount
	artifacts []runlog.ContainerMount
	warnings  []string
}

// newContainerMounts parses --out HOST[:CONTAINER]. A relative HOST is under the
// starting directory, a relative CONTAINER under the workdir.
func newContainerMounts(baseDir, workdir, out string) (*containerMounts, error) {
	host, ctr, _ := strings.Cut(out, ":")
	if host == "" {
		host = "out"
	}
	if !filepath.IsAbs(host) {
		host = filepath.Join(baseDir, host)
	}
	if ctr == "" {
		ctr = "out"
	}
	if !filepath.IsAbs(ctr) {
		ctr = filepath.Join(workdir, ctr)
	}
	ctr = filepath.Clean(ctr)
	if ctr == "/" || ctr == filepath.Clean(workdir) {
		return nil, fmt.Errorf("--out: the container path %s would hide the workdir; use a directory below it", ctr)
	}
	return &containerMounts{baseDir: baseDir, workdir: filepath.Clean(workdir),
		out: runlog.ContainerMount{Role: "out", Host: filepath.Clean(host), Container: ctr}}, nil
}

func under(path, dir string) (string, bool) {
	rel, err := filepath.Rel(dir, path)
	if err != nil || rel == ".." || strings.HasPrefix(rel, "../") {
		return "", false
	}
	return rel, true
}

// hostPath maps a path as the container sees it to the host.
func (m *containerMounts) hostPath(p string) (string, bool) {
	p = filepath.Clean(p)
	if rel, ok := under(p, m.out.Container); ok {
		return filepath.Join(m.out.Host, rel), true
	}
	if rel, ok := under(p, m.workdir); ok {
		return filepath.Join(m.baseDir, rel), true
	}
	return p, true
}

// containerPath maps a host path to where the container sees it.
func (m *containerMounts) containerPath(host string) string {
	if rel, ok := under(host, m.out.Host); ok {
		return filepath.Join(m.out.Container, rel)
	}
	if rel, ok := under(host, m.baseDir); ok {
		return filepath.Join(m.workdir, rel)
	}
	return host
}

// addArtifacts mounts the declared artifacts outside the output directory.
func (m *containerMounts) addArtifacts(plans []*artifactPlan) error {
	var want []runlog.ContainerMount
	for _, p := range plans {
		if p.record != nil && p.record.Status == "pinned" || p.status != "" || p.path == "" {
			continue // remote (the caches), unbound or unresolved
		}
		if _, ok := under(p.path, m.out.Host); ok {
			continue
		}
		if p.role == "input" {
			if _, err := os.Stat(p.path); err != nil {
				continue // missing: the run fails on it, and the runlog says so
			}
			want = append(want, runlog.ContainerMount{Role: "input:" + p.name, Host: p.path,
				Container: m.containerPath(p.path), ReadOnly: true})
			continue
		}
		parent := filepath.Dir(p.path)
		if err := os.MkdirAll(parent, 0o755); err != nil {
			return fmt.Errorf("%s %s: %w", p.role, p.name, err)
		}
		if _, ok := under(parent, m.baseDir); !ok {
			m.warnings = append(m.warnings, fmt.Sprintf("%s %s is outside the starting directory: "+
				"the container gets read-write access to the host directory %s", p.role, p.name, parent))
		}
		want = append(want, runlog.ContainerMount{Role: p.role + ":" + p.name, Host: parent,
			Container: m.containerPath(parent)})
	}
	// Parents first; a mount inside a read-write one (or a read-only one inside
	// a read-only one) is already visible.
	sort.SliceStable(want, func(i, j int) bool { return len(want[i].Container) < len(want[j].Container) })
	for _, w := range want {
		covered := false
		for _, have := range m.artifacts {
			if _, ok := under(w.Container, have.Container); ok && (!have.ReadOnly || w.ReadOnly) {
				covered = true
				break
			}
		}
		if !covered {
			m.artifacts = append(m.artifacts, w)
		}
	}
	return nil
}

// dockerArgs returns the -v flags of the output directory and the artifacts.
func (m *containerMounts) dockerArgs() []string {
	args := []string{"-v", m.out.Host + ":" + m.out.Container}
	for _, a := range m.artifacts {
		v := a.Host + ":" + a.Container
		if a.ReadOnly {
			v += ":ro"
		}
		args = append(args, "-v", v)
	}
	return args
}

func (m *containerMounts) all() []runlog.ContainerMount {
	return append([]runlog.ContainerMount{m.out}, m.artifacts...)
}

// lostWrites turns `docker diff` output into the writes that ended with the
// container (new or changed files outside the mounts, which docker diff
// doesn't list), grouped by their first two path components. /tmp and
// /var/tmp are scratch space and not reported.
func lostWrites(diff string, mountPoints []string) []string {
	changed := map[string]string{}
	for _, line := range strings.Split(diff, "\n") {
		kind, path, ok := strings.Cut(strings.TrimSpace(line), " ")
		if !ok || (kind != "A" && kind != "C") {
			continue
		}
		if _, tmp := under(path, "/tmp"); tmp {
			continue
		}
		if _, tmp := under(path, "/var/tmp"); tmp {
			continue
		}
		mountRelated := false // a mount point (docker creates it) or a directory on the way to one
		for _, mp := range mountPoints {
			if _, ok := under(mp, path); ok {
				mountRelated = true
				break
			}
		}
		if mountRelated {
			continue
		}
		changed[path] = kind
	}
	type group struct {
		files int
		isNew bool
	}
	groups := map[string]*group{}
	for path, kind := range changed {
		leaf := true
		for other := range changed {
			if other != path && strings.HasPrefix(other, path+"/") {
				leaf = false // a directory that only contains the change
				break
			}
		}
		if !leaf {
			continue
		}
		parts := strings.SplitN(strings.TrimPrefix(path, "/"), "/", 3)
		top := "/" + parts[0]
		if len(parts) > 1 {
			top += "/" + parts[1]
		}
		g := groups[top]
		if g == nil {
			g = &group{isNew: true}
			groups[top] = g
		}
		g.files++
		if kind == "C" {
			g.isNew = false
		}
	}
	var out []string
	for top, g := range groups {
		what := "changed"
		if g.isNew {
			what = "new"
		}
		out = append(out, fmt.Sprintf("%s (%s, %d files)", top, what, g.files))
	}
	sort.Strings(out)
	return out
}
