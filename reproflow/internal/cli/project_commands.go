package cli

// Project commands: check, compile, explain, onboard, push, plus the
// spec-aware parts of ship and sail.
//
// These only read the canonical spec (reproflow.spec.json) and the generated
// flake. Everything language-specific is delegated to a plugin
// (see internal/plugin), so the core never parses pyproject.toml & co.

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"

	"reproflow/internal/artifacts"
	"reproflow/internal/nix"
	"reproflow/internal/plugin"
	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

type projectFlags struct {
	force        bool
	execute      bool
	plugin       string
	node         string
	out          string
	to           string
	gpus         string
	seed         *int64
	last         bool
	shmSize      string
	runlogOut    string
	commit       bool
	message      string
	set          string
	rerun        *runlog.RunLog // replaying a container run: compare with it
	dockerArgs   []string       // sail: --docker-arg, repeatable
	cold         bool           // sail: an empty, temporary node cache
	restoreState bool           // replaying a container run: start from its state snapshots
}

// parseProjectFlags parses the flags of a project command; allowed lists the
// flag names (without dashes) the command accepts.
func parseProjectFlags(cmd string, args []string, allowed ...string) (projectFlags, error) {
	f := projectFlags{out: "out"}
	ok := map[string]bool{}
	for _, a := range allowed {
		ok[a] = true
	}
	for len(args) > 0 {
		if args[0] == "-m" && ok["message"] { // git's short form
			args[0] = "--message"
		}
		name, value, hasValue := strings.Cut(strings.TrimLeft(args[0], "-"), "=")
		if !strings.HasPrefix(args[0], "--") || !ok[name] {
			return f, fmt.Errorf("%s: unknown argument %q (accepted: --%s)", cmd, args[0], strings.Join(allowed, ", --"))
		}
		args = args[1:]
		switch name {
		case "force":
			f.force = true
		case "execute":
			f.execute = true
		case "last":
			f.last = true
		case "commit":
			f.commit = true
		case "cold":
			f.cold = true
		default:
			if !hasValue {
				if len(args) == 0 {
					return f, fmt.Errorf("%s: --%s requires a value", cmd, name)
				}
				value, args = args[0], args[1:]
			}
			switch name {
			case "plugin":
				f.plugin = value
			case "node":
				f.node = value
			case "out":
				f.out = value
			case "to":
				f.to = value
			case "gpus":
				f.gpus = value
			case "shm-size":
				f.shmSize = value
			case "docker-arg":
				f.dockerArgs = append(f.dockerArgs, value)
			case "runlog-out":
				f.runlogOut = value
			case "message":
				f.message = value
			case "set":
				f.set = value
			case "seed":
				v, err := strconv.ParseInt(value, 10, 64)
				if err != nil {
					return f, fmt.Errorf("%s: --seed must be an integer, got %q", cmd, value)
				}
				f.seed = &v
			}
		}
	}
	return f, nil
}

// projectDir resolves the project directory of a project command.
func projectDir(flakeRef string) (string, error) {
	if strings.Contains(flakeRef, "#") {
		return "", fmt.Errorf("expected a project directory, got %q", flakeRef)
	}
	abs, err := filepath.Abs(flakeRef)
	if err != nil {
		return "", err
	}
	if st, err := os.Stat(abs); err != nil || !st.IsDir() {
		return "", fmt.Errorf("not a directory: %s", abs)
	}
	return abs, nil
}

func gitRun(dir string, args ...string) (string, int) {
	cmd := exec.Command("git", append([]string{"-C", dir}, args...)...)
	out, err := cmd.Output()
	if err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			return string(out), ee.ExitCode()
		}
		return "", -1
	}
	return string(out), 0
}

func selectPlugin(dir, explicit string) (*plugin.Plugin, error) {
	pinned := ""
	if s, err := spec.Load(dir); err == nil {
		pinned = s.Plugin.Name
	}
	return plugin.Select(plugin.Configured(), dir, explicit, pinned)
}

var findingIcon = map[string]string{"ERROR": "✗", "WARN": "!", "OK": "✓", "INFO": "·"}

func printFindings(title string, findings []plugin.Finding) {
	fmt.Printf("  %s\n", title)
	for _, f := range findings {
		fmt.Printf("    %s %-5s %-26s %s\n", findingIcon[f.Level], f.Level, f.Where, f.Msg)
	}
}

func countErrors(findings []plugin.Finding) int {
	n := 0
	for _, f := range findings {
		if f.Level == "ERROR" {
			n++
		}
	}
	return n
}

// coreChecks are the language-agnostic checks on the spec a plugin would write.
func coreChecks(dir string, fresh []byte) []plugin.Finding {
	var out []plugin.Finding
	add := func(level, where, format string, args ...any) {
		out = append(out, plugin.Finding{Level: level, Where: where, Msg: fmt.Sprintf(format, args...)})
	}

	s, err := spec.Parse(fresh)
	if err != nil {
		add("ERROR", "spec schema", "plugin produced an unreadable spec: %v", err)
		return out
	}
	problems := spec.Validate(s.Raw)
	for _, p := range problems {
		add("ERROR", "spec schema", "%s", p)
	}
	if len(problems) > 0 {
		return out
	}
	add("OK", "spec schema", "%s, %d nodes, plugin %s", spec.SchemaVersion, len(s.Nodes), s.Plugin.Name)

	for _, name := range s.NodeOrder {
		node := s.Nodes[name]
		for _, io := range append(append([]string{}, node.Inputs...), node.Outputs...) {
			if _, ok := s.Artifacts[io]; !ok {
				add("ERROR", "nodes."+name, "artifact %q is used but not declared", io)
			}
		}
		for _, out := range node.Outputs {
			if a, ok := s.Artifacts[out]; ok && a.Source != nil {
				add("ERROR", "nodes."+name, "artifact %q is pinned remote data (%s): it can only be an input", out, a.Source.Ref)
			}
		}
	}
	out = append(out, requirementFindings(s, currentEnvMap())...)

	if _, code := gitRun(dir, "rev-parse", "--git-dir"); code != 0 {
		add("WARN", "git", "not a git repository - nix flakes need tracked files")
	} else {
		// -z: NUL-separated and unquoted (paths may contain spaces or non-ASCII characters)
		lsFiles, _ := gitRun(dir, "ls-files", "-z")
		tracked := map[string]bool{}
		for _, f := range strings.Split(lsFiles, "\x00") {
			if f != "" {
				tracked[f] = true
			}
		}
		var untracked []string
		for _, f := range s.Source.BoundaryFiles {
			if !tracked[f] {
				untracked = append(untracked, f)
			}
		}
		if len(untracked) > 0 {
			if len(untracked) > 5 {
				untracked = append(untracked[:5], "...")
			}
			add("ERROR", "git", "untracked files in the source boundary (nix will not see them): %v", untracked)
		} else {
			add("OK", "git", "%d boundary files tracked", len(s.Source.BoundaryFiles))
		}
		if dirty, err := dirtyFiles(dir); err == nil {
			inBoundary := map[string]bool{}
			for _, f := range s.Source.BoundaryFiles {
				inBoundary[f] = true
			}
			var source, other []string
			for _, f := range dirty {
				if inBoundary[f] {
					source = append(source, f)
				} else {
					other = append(other, f)
				}
			}
			if len(source) > 0 {
				add("WARN", "git", "uncommitted changes in the source: %v - runs are recorded as dirty (pinned by a hash of the changes); commit for a clean identity", source)
			}
			if len(other) > 0 {
				add("INFO", "git", "other uncommitted files in the project: %v", other)
			}
		}
	}

	if data, err := os.ReadFile(spec.Path(dir)); err == nil {
		onDisk, err := spec.Parse(data)
		switch {
		case err != nil:
			add("ERROR", spec.FileName, "unreadable: %v", err)
		case onDisk.SpecDigest != spec.Digest(onDisk.Raw):
			add("ERROR", spec.FileName, "hand-edited (content does not match its own digest) - change the authored inputs instead")
		case onDisk.SpecDigest != s.SpecDigest:
			add("WARN", spec.FileName, "stale - authored inputs changed; run `reproflow compile`")
		default:
			add("OK", spec.FileName, "up to date")
		}
	} else {
		add("INFO", spec.FileName, "not generated yet - run `reproflow compile`")
	}

	if data, err := os.ReadFile(filepath.Join(dir, "flake.nix")); err == nil {
		digest, generated := spec.FlakeDigest(string(data))
		switch {
		case !generated:
			add("WARN", "flake.nix", "not generated by reproflow (hand-written or older tool output)")
		case digest != s.SpecDigest:
			add("WARN", "flake.nix", "stale - run `reproflow compile`")
		default:
			add("OK", "flake.nix", "generated from the current spec")
		}
	} else {
		add("INFO", "flake.nix", "not generated yet")
	}
	return out
}

// runProjectCheck prints plugin and core findings and returns all of them.
func runProjectCheck(dir, explicitPlugin string) ([]plugin.Finding, *plugin.Plugin, error) {
	p, err := selectPlugin(dir, explicitPlugin)
	if err != nil {
		return nil, nil, err
	}
	lang, err := p.Check(dir)
	if err != nil {
		return nil, nil, err
	}
	// Which plugin, from where: a stale RF_PLUGINS in the shell silently overrides the one on PATH.
	from := "PATH"
	if os.Getenv(plugin.EnvVar) != "" {
		from = plugin.EnvVar
	}
	printFindings(fmt.Sprintf("%s %s (%s) - language checks  [%s, from %s]", p.Info.Name, p.Info.Version,
		p.Info.Language, p.Command, from), lang.Findings)

	var core []plugin.Finding
	if fresh, err := p.DryRun(dir); err != nil {
		core = []plugin.Finding{{Level: "ERROR", Where: "plugin", Msg: "could not produce a spec: " + err.Error()}}
	} else {
		core = coreChecks(dir, fresh)
	}
	printFindings("reproflow (core) - spec, git and derived files", core)
	return append(lang.Findings, core...), p, nil
}

func cmdProjectCheck(flakeRef string, args []string) error {
	flags, err := parseProjectFlags("check", args, "plugin")
	if err != nil {
		return err
	}
	dir, err := projectDir(flakeRef)
	if err != nil {
		return err
	}
	findings, _, err := runProjectCheck(dir, flags.plugin)
	if err != nil {
		return err
	}
	n := countErrors(findings)
	fmt.Printf("\n  %d error(s)\n", n)
	if n > 0 {
		return fmt.Errorf("check found %d error(s)", n)
	}
	return nil
}

func compileProject(opts GlobalOptions, dir string, flags projectFlags) (*spec.Spec, error) {
	fmt.Println("== check")
	findings, p, err := runProjectCheck(dir, flags.plugin)
	if err != nil {
		return nil, err
	}
	if n := countErrors(findings); n > 0 && !flags.force {
		return nil, fmt.Errorf("check found %d error(s); fix them first (or pass --force)", n)
	}

	fmt.Printf("\n== compile (plugin %s)\n", p.Info.Name)
	res, err := p.Compile(dir)
	if err != nil {
		return nil, err
	}
	s, err := spec.Load(dir)
	if err != nil {
		return nil, fmt.Errorf("plugin did not write a readable spec: %w", err)
	}
	problems := spec.Validate(s.Raw)
	if s.SpecDigest != spec.Digest(s.Raw) {
		problems = append(problems, "spec_digest does not match the content")
	}
	if len(problems) > 0 {
		return nil, fmt.Errorf("plugin wrote an invalid spec:\n  %s", strings.Join(problems, "\n  "))
	}
	fmt.Printf("  wrote %s  (spec_digest %s, validated)\n", strings.Join(res.Wrote, ", "), s.SpecDigest[:16])

	fmt.Println("\n== lock nix inputs (core)")
	// Nix only sees git-tracked files, so stage the derived files first.
	gitRun(dir, "add", "flake.nix", spec.FileName)
	if err := nix.RunInteractive(nix.Mode(opts.Mode), "flake", "lock", dir); err != nil {
		return nil, fmt.Errorf("nix flake lock failed: %w", err)
	}
	gitRun(dir, "add", "flake.lock")
	// Evaluate the node's base env once now, so runs need a single nix call.
	cachedBaseEnv(nix.Mode(opts.Mode), dir)
	if _, code := gitRun(dir, "rev-parse", "--is-inside-work-tree"); code == 0 && !flags.commit {
		fmt.Println("  staged flake.nix, flake.lock and reproflow.spec.json in git - commit them (or use --commit)")
	}
	return s, nil
}

func cmdCompile(opts GlobalOptions, flakeRef string, args []string) error {
	flags, err := parseProjectFlags("compile", args, "force", "plugin", "commit", "message")
	if err != nil {
		return err
	}
	dir, err := projectDir(flakeRef)
	if err != nil {
		return err
	}
	s, err := compileProject(opts, dir, flags)
	if err != nil || !flags.commit {
		return err
	}
	return commitCompiled(dir, s, flags.message)
}

func displayValue(v any) string {
	if s, ok := v.(string); ok {
		return s
	}
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return fmt.Sprint(v)
	}
	return strings.TrimSpace(buf.String())
}

func cmdExplain(flakeRef string, args []string) error {
	flags, err := parseProjectFlags("explain", args, "node")
	if err != nil {
		return err
	}
	dir, err := projectDir(flakeRef)
	if err != nil {
		return err
	}
	s, err := spec.Load(dir)
	if err != nil {
		return fmt.Errorf("%s not found or unreadable (%v) - run `reproflow compile` first", spec.FileName, err)
	}
	if flags.node != "" {
		if _, ok := s.Nodes[flags.node]; !ok {
			return fmt.Errorf("unknown node %q; nodes: %v", flags.node, s.NodeOrder)
		}
	}

	row := func(ptr string, v any) {
		shown := displayValue(v)
		if r := []rune(shown); len(r) > 58 {
			shown = string(r[:55]) + "..."
		}
		origin, ok := s.Origins[ptr]
		if !ok {
			origin = "derived"
		}
		fmt.Printf("  %-32s %-60s <- %s\n", ptr, shown, origin)
	}

	digest := s.SpecDigest
	if len(digest) > 16 {
		digest = digest[:16]
	}
	fmt.Printf("%s %s   spec_digest %s   plugin %s (%s)\n\n", s.Project.Name, s.Project.Version, digest, s.Plugin.Name, s.Plugin.Language)
	if flags.node == "" {
		row("/project/name", s.Project.Name)
		row("/project/version", s.Project.Version)
		// environment is opaque to the core: show whatever the plugin put there
		for _, key := range s.EnvironmentOrder {
			value := s.Environment[key]
			if m, ok := value.(map[string]any); ok {
				if pkgs, ok := m["packages"]; ok {
					row("/environment/"+key+"/packages", pkgs)
					continue
				}
			}
			row("/environment/"+key, value)
		}
		row("/source/roots", s.Source.Roots)
		row("/source/digest", s.Source.Digest[:min(16, len(s.Source.Digest))])
		row("/default_node", s.DefaultNode)
		for _, name := range sortedAddonNames(s.Addons) {
			a := s.Addons[name]
			if a.Package != "" {
				row("/addons/"+name, a.Package+" (dependency)")
			} else {
				row("/addons/"+name, fmt.Sprintf("v%d %s", a.Version, a.Path))
			}
		}
		fmt.Println()
	}
	for _, name := range s.NodeOrder {
		if flags.node != "" && name != flags.node {
			continue
		}
		node := s.Nodes[name]
		ptr := "/nodes/" + name
		row(ptr+"/run", node.Run)
		if node.Template != "" {
			row(ptr+"/template", node.Template)
		}
		if node.Profile != nil {
			row(ptr+"/profile/level", node.Profile.Level)
			if len(node.Profile.Frameworks) > 0 {
				row(ptr+"/profile/frameworks", node.Profile.Frameworks)
			}
			row(ptr+"/profile/env", node.Profile.Env)
		}
		if node.Seed != nil {
			seed := node.Seed.Describe()
			if node.Seed.Default != nil {
				seed += fmt.Sprintf(" (default %d)", *node.Seed.Default)
			}
			row(ptr+"/seed", seed)
		}
		if node.Options != nil && len(node.Options.Env) > 0 {
			row(ptr+"/options", node.Options)
		}
		if len(node.HostRequirements) > 0 {
			row(ptr+"/host_requirements", spec.RequirementNames(node.HostRequirements))
		}
		for _, io := range []struct {
			role  string
			names []string
		}{{"input", node.Inputs}, {"output", node.Outputs}} {
			for _, a := range io.names {
				v := io.role + " " + a + ": unbound (declared, not fingerprinted)"
				if b, ok := node.Bindings[a]; ok {
					v = io.role + " " + a + ": " + b.Describe()
					if b.Default != "" {
						v += " (default " + b.Default + ")"
					}
				}
				row(ptr+"/bindings/"+a, v)
			}
		}
		entry := ""
		if name != s.DefaultNode {
			entry = " --entrypoint " + s.Container.Entrypoints[name]
		}
		fmt.Printf("  %-32s launch: reproflow run .#%s -- <args>   |   nix run .#%s -- <args>\n", "", name, name)
		fmt.Printf("  %-32s         reproflow sail --node %s -- <args>   |   docker run%s %s <args>\n\n", "", name, entry, s.Container.Image)
	}
	fmt.Println("  (reads reproflow.spec.json only; run `reproflow check` to compare with the authored inputs)")
	return nil
}

type imageInspect struct {
	ID     string `json:"Id"`
	Config struct {
		Labels map[string]string `json:"Labels"`
	} `json:"Config"`
}

// reportImageProvenance compares the spec digest label of the loaded image with the spec on disk.
func reportImageProvenance(s *spec.Spec) (*imageInspect, error) {
	return reportImageProvenanceTo(os.Stdout, s)
}

func reportImageProvenanceTo(w io.Writer, s *spec.Spec) (*imageInspect, error) {
	out, err := exec.Command("docker", "image", "inspect", s.Container.Image).Output()
	if err != nil {
		return nil, fmt.Errorf("docker image inspect %s failed: %w", s.Container.Image, err)
	}
	var infos []imageInspect
	if err := json.Unmarshal(out, &infos); err != nil || len(infos) == 0 {
		return nil, fmt.Errorf("unexpected docker image inspect output")
	}
	info := &infos[0]
	label := info.Config.Labels["dev.reproflow.spec-digest"]
	fmt.Fprintf(w, "  image  %s  %s\n", s.Container.Image, info.ID[:min(19, len(info.ID))])
	if label == s.SpecDigest {
		fmt.Fprintf(w, "  ✓ image label spec-digest matches %s (%s)\n", spec.FileName, label[:16])
	} else {
		fmt.Fprintf(w, "  ! image label spec-digest %q != %s %s - recompile?\n", label, spec.FileName, s.SpecDigest[:16])
	}
	return info, nil
}

func cmdOnboard(opts GlobalOptions, flakeRef string, args []string) error {
	flags, err := parseProjectFlags("onboard", args, "force", "plugin", "commit", "message")
	if err != nil {
		return err
	}
	dir, err := projectDir(flakeRef)
	if err != nil {
		return err
	}
	s, err := compileProject(opts, dir, flags)
	if err != nil {
		return err
	}
	if flags.commit {
		if err := commitCompiled(dir, s, flags.message); err != nil {
			return err
		}
	} else if _, code := gitRun(dir, "diff", "--cached", "--quiet"); code != 0 {
		fmt.Println("\n  note: derived files are staged but not committed (--commit commits them); the build uses them anyway")
	}
	fmt.Println("\n== ship")
	if err := shipImage(opts, dir, nil); err != nil {
		return err
	}
	info, err := reportImageProvenance(s)
	if err != nil {
		return err
	}

	fmt.Println("\n== onboarded")
	fmt.Printf("  image        %s  %s\n", s.Container.Image, info.ID[:min(19, len(info.ID))])
	fmt.Printf("  spec digest  %s\n", s.SpecDigest[:16])
	for _, name := range s.NodeOrder {
		prof := "none"
		if p := s.Nodes[name].Profile; p != nil {
			prof = p.Name
		}
		fmt.Printf("  node         %-10s profile=%s\n", name, prof)
	}
	fmt.Println("\n  next:")
	for _, name := range s.NodeOrder {
		seed := ""
		if s.Nodes[name].Seed != nil {
			seed = " --seed 1"
		}
		fmt.Printf("    reproflow sail --node %s%s -- <args>   # outputs written to out/ land in ./out\n", name, seed)
	}
	fmt.Println("    reproflow push --to <registry>                  # dry run")
	return nil
}

// sailFromSpec runs the container of a compiled project with ./out mounted.
func sailFromSpec(dir string, s *spec.Spec, flags projectFlags, appArgs []string) error {
	node := flags.node
	if node == "" {
		node = s.DefaultNode
	}
	entrypoint, ok := s.Container.Entrypoints[node]
	if !ok {
		return fmt.Errorf("unknown node %q; nodes: %v", node, s.NodeOrder)
	}
	workdir := s.Container.Workdir
	if workdir == "" {
		workdir = "/work"
	}
	mounts, err := newContainerMounts(mustGetwd(), workdir, flags.out)
	if err != nil {
		return err
	}
	outDir, outMount := mounts.out.Host, mounts.out.Container
	if err := os.MkdirAll(outDir, 0o755); err != nil {
		return err
	}
	// Run the container as the invoking user, so files written to the mount
	// belong to them. If that can't be arranged, fall back to a world-writable dir.
	userArgs, ok := containerUserArgs()
	if !ok {
		if err := os.Chmod(outDir, 0o777); err != nil {
			return err
		}
	}

	// The app wrapper starts from an empty env (repro mode) and only forwards
	// the variables it is given, so seed and report path travel explicitly.
	const reportName = ".reproflow-runtime.json"
	hostReport := filepath.Join(outDir, reportName)
	_ = os.Remove(hostReport)
	forward := map[string]string{RuntimeReportEnv: outMount + "/" + reportName}
	var info *runlog.SeedInfo
	if b := s.Nodes[node].Seed; b != nil {
		var err error
		appArgs, info, err = resolveSeed(*b, flags.seed, forward, nil, "repro", appArgs)
		if err != nil {
			return err
		}
		logf("Seed for node %s: %s (%s)", node, seedDisplay(info), info.Binding)
	} else if flags.seed != nil {
		return fmt.Errorf("sail: node %q declares no seed binding", node)
	}
	if nw := s.Nodes[node].Network; nw != nil {
		logf("WARNING: node %s declares network = %q, but container runs don't go through the network recorder yet: "+
			"this run's traffic is not recorded", node, nw.Mode)
	}
	parameters, err := checkCall(node, s.Nodes[node].Interface, appArgs, envLookup(forward, s.Nodes[node].Env))
	if err != nil {
		return err
	}
	registerProjectFingerprints(dir)
	plans := planArtifacts(s, node, appArgs, envLookup(forward, s.Nodes[node].Env), workdir, mounts.hostPath)
	var stateWarnings []string
	if flags.rerun != nil {
		if stateWarnings, err = replayStates(plans, flags.rerun.Artifacts, flags.restoreState); err != nil {
			return err
		}
	}
	if err := mounts.addArtifacts(plans); err != nil {
		return err
	}
	for _, m := range mounts.artifacts {
		ro := ""
		if m.ReadOnly {
			ro = ", read-only"
		}
		logf("Mount (%s%s): %s -> %s", m.Role, ro, m.Host, m.Container)
	}
	// By name (-e NAME=value, listed in RF_ENV_PASS): the wrapper takes the values
	// verbatim. RF_ENV as well, for images whose wrapper predates RF_ENV_PASS.
	var rfEnv, names []string
	for _, k := range sortedStringKeys(forward) {
		rfEnv = append(rfEnv, k+"="+forward[k])
		names = append(names, k)
	}
	// Not --rm: after the run, `docker diff` shows what was written outside the
	// mounts (and is lost); the container is removed then.
	containerName := "reproflow-" + runlog.NewRunID()[:16]
	defer exec.Command("docker", "rm", "-f", containerName).Run()
	dockerArgs := append([]string{"run", "--name", containerName}, mounts.dockerArgs()...)
	dockerArgs = append(dockerArgs, "-e", "RF_ENV="+strings.Join(rfEnv, " "), "-e", "RF_ENV_PASS="+strings.Join(names, " "))
	for _, k := range names {
		dockerArgs = append(dockerArgs, "-e", k+"="+forward[k])
	}
	dockerArgs = append(dockerArgs, userArgs...)
	// /dev/shm: the plugin's choice for this node (e.g. Python data loaders with
	// worker processes need more than Docker's 64 MB), --shm-size over it;
	// "default" keeps Docker's.
	shm := s.Container.ShmSize[node]
	if flags.shmSize != "" {
		shm = flags.shmSize
	}
	if shm != "" && shm != "default" {
		dockerArgs = append(dockerArgs, "--shm-size", shm)
	}
	// Nodes with a GPU host requirement get the host's GPUs (the container
	// runtime mounts the driver libraries; the node's own bridge finds them).
	gpus := flags.gpus
	if gpus == "" && s.Nodes[node].NeedsDevice(spec.DeviceGPU) {
		gpus = "all"
	}
	if gpus != "" && gpus != "none" {
		dockerArgs = append(dockerArgs, "--gpus", gpus)
	}
	// Remote artifacts kept out of the Nix store (store = false): the container
	// shares the host's verified cache instead of fetching them again.
	cacheMounts := []runlog.ContainerMount{}
	if cache := artifactCacheFor(s, node); cache != "" {
		cache = containerCacheDir(cache, outDir, "artifacts")
		dockerArgs = append(dockerArgs, "-v", cache+":"+containerArtifactCache, "-e", "RF_ARTIFACT_CACHE="+containerArtifactCache)
		cacheMounts = append(cacheMounts, runlog.ContainerMount{Role: "artifact-cache", Host: cache, Container: containerArtifactCache})
	}
	// The node's cache (its XDG_CACHE_HOME) is the host run's: same node, same
	// environment. --cold: an empty, temporary one, removed after the run.
	nodeCachePath, nodeCache, err := prepareNodeCache(dir, s, node, flags.cold)
	if err != nil {
		return fmt.Errorf("node cache: %w", err)
	}
	if flags.cold {
		defer os.RemoveAll(nodeCachePath)
	}
	if alt := containerCacheDir(nodeCachePath, outDir, "cache/"+filepath.Base(nodeCachePath)); alt != nodeCachePath {
		nodeCachePath, nodeCache = alt, describeCache(alt, nodeCache.EnvironmentKey)
	}
	logf("Cache: %s (%s)", nodeCachePath, nodeCache.State)
	dockerArgs = append(dockerArgs, "-v", nodeCachePath+":"+containerNodeCache, "-e", "RF_CACHE_DIR="+containerNodeCache)
	cacheMounts = append(cacheMounts, runlog.ContainerMount{Role: "node-cache", Host: nodeCachePath, Container: containerNodeCache})
	// The user's own docker flags: recorded, and the run is labelled overridden.
	dockerArgs = append(dockerArgs, flags.dockerArgs...)
	// Always explicit: the image's default entrypoint is chosen by the
	// generated flake and need not match the spec's default node.
	dockerArgs = append(dockerArgs, "--entrypoint", entrypoint)
	dockerArgs = append(dockerArgs, s.Container.Image)
	dockerArgs = append(dockerArgs, appArgs...)
	logf("docker %s", strings.Join(dockerArgs, " "))
	start := time.Now()
	cmd := exec.Command("docker", dockerArgs...)
	var stdout, stderr bytes.Buffer
	cmd.Stdin = os.Stdin
	cmd.Stdout = io.MultiWriter(os.Stdout, &stdout)
	cmd.Stderr = io.MultiWriter(os.Stderr, &stderr)
	runErr := cmd.Run()
	if runErr != nil && strings.Contains(stderr.String(), "mount source path") && strings.Contains(stderr.String(), "permission denied") {
		// e.g. a directory on the way is private (0700) and the daemon's user can't enter it
		// (network file systems with root squashing, rootless setups)
		logf("hint: the Docker daemon can't enter a mounted directory; make the directories on the way searchable "+
			"for it (chmod o+x), or pass --out a directory it can reach (the output directory now: %s)", outDir)
	}
	exitCode := 0
	if runErr != nil {
		exitCode = -1
		if ee, ok := runErr.(*exec.ExitError); ok {
			exitCode = ee.ExitCode()
		}
	}

	var lost []string
	if diff, err := exec.Command("docker", "diff", containerName).Output(); err == nil {
		var points []string
		for _, m := range append(mounts.all(), cacheMounts...) {
			points = append(points, m.Container)
		}
		lost = lostWrites(string(diff), points)
	}
	artifactRecords := finishArtifacts(plans)
	var comparison map[string]string
	if flags.rerun != nil {
		comparison = artifacts.Compare(flags.rerun.Artifacts, artifactRecords)
	}
	nodeSpec := s.Nodes[node]
	report := collectRuntimeReport(hostReport, info, nodeSpec.ExpectsReport())
	logRuntimeReport(report)

	// Container runs are recorded like `reproflow run`, with the image as target.
	runlogPath := flags.runlogOut
	if runlogPath == "" {
		var err error
		if runlogPath, err = defaultRunLogPath(dir); err != nil {
			return err
		}
	}
	options := map[string]string{}
	for k, v := range forward {
		if k != RuntimeReportEnv {
			options[k] = v
		}
	}
	var profile *runlog.RuntimeProfile
	if nodeSpec.Profile != nil {
		profile = &runlog.RuntimeProfile{Name: nodeSpec.Profile.Name, Frameworks: nodeSpec.Profile.Frameworks, Family: nodeSpec.Profile.Family, Level: nodeSpec.Profile.Level, Env: nodeSpec.Profile.Env}
	}
	status := "success"
	if exitCode != 0 {
		status = "failure"
	}
	rl := runlog.RunLog{
		SchemaVersion:    runlog.SchemaVersion,
		ReproflowVersion: runlog.ReproflowVersion,
		RunID:            runlog.NewRunID(),
		CreatedAt:        start.UTC(),
		DurationSeconds:  time.Since(start).Seconds(),
		Status:           status,
		Target: runlog.Target{Kind: runlog.TargetKindImage, Image: &runlog.ImageTarget{
			Ref: s.Container.Image, Digest: imageID(s.Container.Image), Runtime: "docker",
			Node: node, ProjectDir: dir, SpecDigest: s.SpecDigest,
		}},
		Executor: currentExecutorInfo(),
		Invocation: runlog.Invocation{
			Args:               appArgs,
			WorkingDirectory:   workdir,
			NodeEnvAssembly:    "node",
			HostRequirements:   spec.RequirementNames(nodeSpec.HostRequirements),
			NodeCache:          nodeCache,
			Seed:               info,
			EnvConfig:          runlog.EnvConfig{Mode: "repro"},
			RuntimeEnv:         maskedEnv(mergeEnv(mergeEnv(cachedBaseEnv("nix", dir), nodeSpec.Env), options)),
			RuntimeProfile:     profile,
			ContainerArgs:      dockerArgs,
			ContainerMounts:    append(mounts.all(), cacheMounts...),
			ContainerUserFlags: flags.dockerArgs,
			Parameters:         parameters,
			OverrideWarnings:   dockerArgWarnings(flags.dockerArgs),
		},
		IO:                 runlog.IO{Stdout: stdout.String(), Stderr: stderr.String()},
		Exit:               runlog.ExitInfo{ExitCode: exitCode},
		RuntimeReport:      report,
		Reproducibility:    reproducibilityOf(flags.dockerArgs),
		Artifacts:          artifactRecords,
		RerunOf:            rerunID(flags.rerun),
		ArtifactComparison: comparison,
		Warnings:           sailWarnings(stateWarnings, mounts.warnings, lost, artifactWarnings(artifactRecords)),
		UndeclaredWrites:   lost,
	}
	if err := runlog.WriteRunLog(runlogPath, &rl); err != nil {
		return fmt.Errorf("failed to write runlog: %w", err)
	}
	addSnapshotRoots(runlogPath, artifactRecords)
	logArtifacts(artifactRecords, comparison)
	for _, w := range rl.Warnings {
		logf("WARNING: %s", w)
	}
	logf("Run log written to %s", runlogPath)
	if runErr != nil {
		return fmt.Errorf("container exited with code %d", exitCode)
	}
	return nil
}

func imageID(image string) string {
	out, err := exec.Command("docker", "image", "inspect", image, "--format", "{{.Id}}").Output()
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(out))
}

func sortedAddonNames(m map[string]spec.Addon) []string {
	names := make([]string, 0, len(m))
	for k := range m {
		names = append(names, k)
	}
	sort.Strings(names)
	return names
}

func sortedStringKeys(m map[string]string) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

func cmdPush(flakeRef string, args []string) error {
	flags, err := parseProjectFlags("push", args, "to", "execute")
	if err != nil {
		return err
	}
	if flags.to == "" {
		return fmt.Errorf("push: --to <registry> is required, e.g. --to registry.example.com/team")
	}
	dir, err := projectDir(flakeRef)
	if err != nil {
		return err
	}
	s, err := spec.Load(dir)
	if err != nil {
		return fmt.Errorf("%s not found - run `reproflow compile` first", spec.FileName)
	}
	target := strings.TrimRight(flags.to, "/") + "/" + s.Container.Image
	steps := [][]string{{"tag", s.Container.Image, target}, {"push", target}}
	for _, step := range steps {
		prefix := "(dry run) "
		if flags.execute {
			prefix = ""
		}
		fmt.Printf("%sdocker %s\n", prefix, strings.Join(step, " "))
		if flags.execute {
			if err := nix.RunExternal("docker", step...); err != nil {
				return err
			}
		}
	}
	if !flags.execute {
		fmt.Println("pass --execute to run these commands")
	}
	return nil
}

type runSummary struct {
	path    string
	created time.Time
	node    string
	where   string
	status  string
	label   string
	seed    string
	rerunOf string
}

// cmdRuns lists the runs of a project (runlogs live outside the worktree).
func cmdRuns(flakeRef string, args []string) error {
	flags, err := parseProjectFlags("runs", args, "last", "node")
	if err != nil {
		return err
	}
	dir := runlogDirFor(flakeRef)
	paths, _ := filepath.Glob(filepath.Join(dir, "*.runlog.json"))
	var runs []runSummary
	for _, p := range paths {
		rl, err := runlog.ReadRunLog(p)
		if err != nil {
			continue
		}
		r := runSummary{path: p, created: rl.CreatedAt, status: rl.Status, label: rl.Reproducibility, rerunOf: rl.RerunOf, where: "host"}
		switch {
		case rl.Target.Flake != nil:
			if _, n, ok := strings.Cut(rl.Target.Flake.UserFlakeRef, "#"); ok {
				r.node = n
			}
		case rl.Target.Image != nil:
			r.node, r.where = rl.Target.Image.Node, "container"
		}
		if rl.Invocation.Seed != nil && rl.Invocation.Seed.Value != nil {
			r.seed = strconv.FormatInt(*rl.Invocation.Seed.Value, 10)
		}
		if flags.node == "" || r.node == flags.node {
			runs = append(runs, r)
		}
	}
	sort.Slice(runs, func(i, j int) bool { return runs[i].created.Before(runs[j].created) })
	if flags.last {
		if len(runs) == 0 {
			return fmt.Errorf("no runs in %s", dir)
		}
		fmt.Println(runs[len(runs)-1].path)
		return nil
	}
	fmt.Printf("%-20s %-16s %-10s %-8s %-19s %-5s %s\n", "created (UTC)", "node", "where", "status", "reproducibility", "seed", "runlog")
	for _, r := range runs {
		label := r.label
		if r.rerunOf != "" {
			label += " (replay)"
		}
		fmt.Printf("%-20s %-16s %-10s %-8s %-19s %-5s %s\n", r.created.Format("2006-01-02 15:04:05"), r.node, r.where, r.status, label, r.seed, filepath.Base(r.path))
	}
	fmt.Printf("\n%d run(s) in %s\n", len(runs), dir)
	return nil
}

// containerUserArgs returns docker flags that make the container run as the
// invoking user, so files it writes to mounted directories are theirs:
//   - rootless docker: container root already is the invoking user (no flags);
//   - userns-remap: --userns=host --user UID:GID (remapping would otherwise
//     turn the user into an unrelated subordinate UID);
//   - plain docker: --user UID:GID.
//
// ok is false if docker can't be queried.
func containerUserArgs() ([]string, bool) {
	out, err := exec.Command("docker", "info", "--format", "{{json .SecurityOptions}}").Output()
	if err != nil {
		return nil, false
	}
	opts := string(out)
	user := fmt.Sprintf("%d:%d", os.Getuid(), os.Getgid())
	switch {
	case strings.Contains(opts, "rootless"):
		return nil, true
	case strings.Contains(opts, "name=userns"):
		return []string{"--userns=host", "--user", user}, true
	default:
		return []string{"--user", user}, true
	}
}

func rerunID(log *runlog.RunLog) string {
	if log == nil {
		return ""
	}
	return log.RunID
}

func dockerArgWarnings(args []string) []string {
	if len(args) == 0 {
		return nil
	}
	return []string{"docker flags added with --docker-arg: " + strings.Join(args, " ")}
}

func reproducibilityOf(dockerArgs []string) string {
	if len(dockerArgs) > 0 {
		return "overridden"
	}
	return "baseline"
}

func sailWarnings(state, mounts, lost, artifacts []string) []string {
	out := append(append([]string{}, state...), mounts...)
	if len(lost) > 0 {
		out = append(out, "the run wrote outside its mounts, and these files ended with the container: "+
			strings.Join(lost, ", ")+" - declare them (an output, or state if a later run reads them) so they are kept and recorded")
	}
	return append(out, artifacts...)
}
