package cli

// `reproflow show [RUNLOG|ref] [--node NAME] [--json]`: a runlog in readable form.
// Without a runlog path it shows the project's last run (of --node, if given).

import (
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"reproflow/internal/runlog"
)

func cmdShow(target string, args []string) error {
	node, asJSON := "", false
	for i := 0; i < len(args); i++ {
		switch a := args[i]; {
		case a == "--json":
			asJSON = true
		case a == "--node" && i+1 < len(args):
			i++
			node = args[i]
		case strings.HasPrefix(a, "--node="):
			node = strings.TrimPrefix(a, "--node=")
		default:
			return fmt.Errorf("show: unknown argument %q (accepted: --node NAME, --json)", a)
		}
	}
	path := target
	if !strings.HasSuffix(target, ".runlog.json") {
		last, err := lastRunlog(target, node)
		if err != nil {
			return err
		}
		path = last
	}
	if asJSON {
		data, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		_, err = os.Stdout.Write(data)
		return err
	}
	rl, err := runlog.ReadRunLog(path)
	if err != nil {
		return err
	}
	printRunlog(path, rl)
	return nil
}

// lastRunlog returns the newest runlog of the project at flakeRef (of node, if set).
func lastRunlog(flakeRef, node string) (string, error) {
	dir := runlogDirFor(flakeRef)
	paths, _ := filepath.Glob(filepath.Join(dir, "*.runlog.json"))
	best, bestAt := "", ""
	for _, p := range paths {
		rl, err := runlog.ReadRunLog(p)
		if err != nil {
			continue
		}
		if node != "" && runlogNode(rl) != node {
			continue
		}
		if at := rl.CreatedAt.UTC().Format("20060102T150405.000000000"); at > bestAt {
			best, bestAt = p, at
		}
	}
	if best == "" {
		return "", fmt.Errorf("no runs in %s", dir)
	}
	return best, nil
}

func runlogNode(rl *runlog.RunLog) string {
	switch {
	case rl.Target.Flake != nil:
		if _, n, ok := strings.Cut(rl.Target.Flake.UserFlakeRef, "#"); ok {
			return n
		}
	case rl.Target.Image != nil:
		return rl.Target.Image.Node
	}
	return ""
}

func printRunlog(path string, rl *runlog.RunLog) {
	row := func(key, format string, a ...interface{}) {
		fmt.Printf("%-16s %s\n", key, fmt.Sprintf(format, a...))
	}
	inv := rl.Invocation
	row("runlog", "%s", path)
	where := "host"
	if rl.Target.Image != nil {
		where = "container " + rl.Target.Image.Ref
	}
	row("node", "%s (%s)", runlogNode(rl), where)
	label := rl.Reproducibility
	if rl.RerunOf != "" {
		label += ", replay of " + rl.RerunOf
	}
	row("run", "%s, exit %d, %.1fs, %s UTC", rl.Status, rl.Exit.ExitCode, rl.DurationSeconds, rl.CreatedAt.UTC().Format("2006-01-02 15:04:05"))
	row("label", "%s", label)
	if f := rl.Target.Flake; f != nil {
		src := f.LocalSourceIdentity
		if src == "" {
			src = f.ResolvedFlakeRef
		}
		row("source", "%s", src)
	}
	if s := inv.Seed; s != nil {
		v := s.Raw
		if s.Value != nil {
			v = fmt.Sprint(*s.Value)
		}
		if v == "" {
			v = "unset"
		}
		row("seed", "%s (%s, from %s)", v, s.Binding, s.Source)
	}
	if p := inv.RuntimeProfile; p != nil {
		level := p.Level
		if level == "" {
			level = p.Name
		}
		row("profile", "%s over %s", level, joinOr(p.Frameworks, "no framework"))
	} else {
		row("profile", "none declared")
	}
	if r := rl.RuntimeReport; r != nil {
		row("in-process", "%s", r.Status)
	}
	if len(inv.EnvConfig.EnvVars) > 0 {
		row("overrides", "%s", strings.Join(sortedKV(inv.EnvConfig.EnvVars), " "))
	}
	if len(inv.Args) > 0 {
		row("arguments", "%s", strings.Join(inv.Args, " "))
	}
	if len(inv.Parameters) > 0 {
		fmt.Println("parameters")
		for _, p := range inv.Parameters {
			where := p.Flag
			if p.Channel == "env" {
				where = "$" + p.Name
			}
			value := p.Value
			if p.Masked {
				value = "(secret, not recorded)"
			} else if p.Source == "unset" {
				value = "-"
			}
			role := ""
			if p.Role != "" {
				role = " [" + p.Role + "]"
			}
			fmt.Printf("  %-18s %-24s %s%s\n", where, value, p.Source, role)
		}
	}
	if d := inv.HostNvidiaDriver; d != nil && d.Version != "" {
		row("gpu driver", "%s (%s)", d.Version, d.Status)
	}
	if len(rl.Artifacts) > 0 {
		fmt.Println("artifacts")
		names := make([]string, 0, len(rl.Artifacts))
		for n := range rl.Artifacts {
			names = append(names, n)
		}
		sort.Strings(names)
		for _, n := range names {
			a := rl.Artifacts[n]
			fp := a.Fingerprint
			if len(fp) > 23 {
				fp = fp[:23]
			}
			extra := ""
			if c := rl.ArtifactComparison[n]; c != "" {
				extra = "  " + c
			}
			if a.Role == "state" && a.Before != "" {
				before := a.Before
				if len(before) > 23 {
					before = before[:23]
				}
				extra += "  (before the run: " + before + ")"
			}
			fmt.Printf("  %-7s %-18s %-23s %-15s %s%s\n", a.Role, n, fp, a.Strategy, a.Path, extra)
		}
	}
	if n := rl.Network; n != nil {
		row("network", "%s: %d request(s), hosts %s", n.Mode, n.Requests, joinOr(n.Hosts, "-"))
	}
	for name, s := range rl.Services {
		row("service "+name, "%s (%s), identity %s", s.Endpoint, s.EndpointSource, s.IdentityCheck)
	}
	if s := rl.Service; s != nil {
		row("serves", "%s, identity %s", s.Listen, s.IdentityMode)
	}
	for _, w := range rl.UndeclaredWrites {
		row("undeclared", "%s", w)
	}
	for _, w := range inv.OverrideWarnings {
		row("override", "%s", w)
	}
	for _, w := range rl.Warnings {
		row("warning", "%s", w)
	}
}

func joinOr(xs []string, empty string) string {
	if len(xs) == 0 {
		return empty
	}
	return strings.Join(xs, ", ")
}

func sortedKV(m map[string]string) []string {
	out := make([]string, 0, len(m))
	for k, v := range m {
		out = append(out, k+"="+v)
	}
	sort.Strings(out)
	return out
}
