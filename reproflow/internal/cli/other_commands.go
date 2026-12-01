package cli

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"reproflow/internal/nix"
	"reproflow/internal/spec"
	"strings"
	"time"
)

func cmdMetadata(opts GlobalOptions, flakeRef string) error {
	if err := nix.RunInteractive(nix.Mode(opts.Mode), "flake", "metadata", flakeRef); err != nil {
		return err
	}
	outpath, err := nix.RunCapture(nix.Mode(opts.Mode), "path-info", flakeRef)
	if err != nil || outpath == "" {
		fmt.Println()
		fmt.Println("Flake has not been build yet.")
		return nil
	}
	if _, err := os.Stat(outpath); err != nil {
		fmt.Println()
		fmt.Println("Flake has not been build yet.")
		return nil
	}

	fmt.Println()
	fmt.Println("Flake result files")
	fmt.Printf("Local store path: %s\n", outpath)
	fmt.Println("Package Versions: pkg hash")

	if !nix.Have("nix-store") {
		return fmt.Errorf("nix-store not found")
	}
	cmdArgs := []string{"-q", "--references", outpath}
	out, err := nix.RunExternalCapture("nix-store", cmdArgs...)
	if err != nil {
		return err
	}
	lines := strings.Split(strings.TrimSpace(out), "\n")
	type entry struct {
		name string
		hash string
	}
	seen := map[string]entry{}
	for _, p := range lines {
		if p == "" {
			continue
		}
		bn := filepath.Base(p)
		parts := strings.SplitN(bn, "-", 2)
		if len(parts) != 2 {
			continue
		}
		hash := parts[0]
		pkgname := parts[1]
		if _, ok := seen[pkgname]; !ok {
			seen[pkgname] = entry{name: pkgname, hash: hash}
		}
	}
	var names []string
	for n := range seen {
		names = append(names, n)
	}
	// naive sort
	for i := 0; i < len(names); i++ {
		for j := 0; j < len(names)-1-i; j++ {
			if names[j] > names[j+1] {
				names[j], names[j+1] = names[j+1], names[j]
			}
		}
	}
	for _, n := range names {
		e := seen[n]
		fmt.Printf("%s %s\n", e.name, e.hash)
	}
	return nil
}

func cmdDevelop(opts GlobalOptions, flakeRef string, args []string) error {
	base := append([]string{"develop", flakeRef}, args...)
	return nix.RunInteractive(nix.Mode(opts.Mode), base...)
}

func cmdRelock(opts GlobalOptions, flakeRef string, args []string) error {
	// --commit [-m MSG] are ours; everything else goes to `nix flake update`.
	commit, message := false, ""
	var nixArgs []string
	for i := 0; i < len(args); i++ {
		switch {
		case args[i] == "--commit":
			commit = true
		case (args[i] == "-m" || args[i] == "--message") && i+1 < len(args):
			message = args[i+1]
			i++
		case strings.HasPrefix(args[i], "--message="):
			message = strings.TrimPrefix(args[i], "--message=")
		default:
			nixArgs = append(nixArgs, args[i])
		}
	}
	base := append([]string{"flake", "update", "--flake", flakeRef}, nixArgs...)
	if err := nix.RunInteractive(nix.Mode(opts.Mode), base...); err != nil {
		return err
	}
	fmt.Println("Lockfile updated.")
	if !commit {
		return nil
	}
	dir := detectLocalFlakePath(flakeRef)
	if dir == "" {
		return fmt.Errorf("--commit needs a local flake")
	}
	if message == "" {
		message = "reproflow relock: update flake.lock"
	}
	return commitPaths(dir, []string{"flake.lock"}, message)
}

func cmdBuild(opts GlobalOptions, flakeRef string, args []string) error {
	target := flakeRef
	if !strings.Contains(flakeRef, "#") {
		target = flakeRef + "#node"
	}
	base := append([]string{"build", target}, args...)
	return nix.RunInteractive(nix.Mode(opts.Mode), base...)
}

func cmdLive(opts GlobalOptions, flakeRef string, extraCmdArgs, extraRunArgs []string) error {
	baseUpdate := append([]string{"flake", "update", "--flake", flakeRef}, extraCmdArgs...)
	if err := nix.RunInteractive(nix.Mode(opts.Mode), baseUpdate...); err != nil {
		return err
	}
	return cmdRun(opts, flakeRef, nil, extraRunArgs)
}

func cmdShip(opts GlobalOptions, flakeRef string, extraCmdArgs []string) error {
	if err := shipImage(opts, flakeRef, extraCmdArgs); err != nil {
		return err
	}
	// Compiled projects: check the image carries the provenance of the current spec.
	if dir := detectLocalFlakePath(flakeRef); dir != "" {
		if s, err := spec.Load(dir); err == nil {
			_, err := reportImageProvenance(s)
			return err
		}
	}
	return nil
}

func shipImage(opts GlobalOptions, flakeRef string, extraCmdArgs []string) error {
	if !nix.Have("docker") {
		return fmt.Errorf("docker not found")
	}
	target := flakeRef + "#container"
	// The build log by default: an image build can take minutes, and without it
	// nothing shows progress. --quiet: only nix's own messages.
	logs := []string{"--print-build-logs"}
	var rest []string
	for _, a := range extraCmdArgs {
		if a == "--quiet" {
			logs = nil
		} else {
			rest = append(rest, a)
		}
	}
	base := append(append([]string{"build", target}, logs...), rest...)
	base = append(base, "--print-out-paths", "--no-link")
	logf("Building the image: nix build %s (a first build can take minutes; --quiet hides the build log)", target)
	start := time.Now()
	out, err := nix.RunCapture(nix.Mode(opts.Mode), base...)
	if err != nil {
		return fmt.Errorf("nix build for container failed: %w", err)
	}
	tarballPath := strings.TrimSpace(out)
	if tarballPath == "" {
		return fmt.Errorf("empty tarball path from nix build")
	}
	f, err := os.Open(tarballPath)
	if err != nil {
		return fmt.Errorf("cannot read tarball: %w", err)
	}
	defer f.Close()
	size := int64(0)
	if st, err := f.Stat(); err == nil {
		size = st.Size()
	}
	logf("Built in %s: %s (%s); loading it into docker...", time.Since(start).Round(time.Second), tarballPath, humanBytes(size))
	cmd := exec.Command("docker", "load")
	cmd.Stdin, cmd.Stdout, cmd.Stderr = f, os.Stdout, os.Stderr
	return cmd.Run()
}

func cmdSail(opts GlobalOptions, flakeRef string, extraCmdArgs, extraRunArgs []string) error {
	if !nix.Have("docker") {
		return fmt.Errorf("docker not found")
	}
	// Compiled projects: the spec knows the image, the node entrypoints and the workdir.
	if dir := detectLocalFlakePath(flakeRef); dir != "" {
		if s, err := spec.Load(dir); err == nil {
			flags, err := parseProjectFlags("sail", extraCmdArgs, "node", "out", "seed", "gpus", "shm-size", "runlog-out", "docker-arg", "cold")
			if err != nil {
				return err
			}
			return sailFromSpec(dir, s, flags, extraRunArgs)
		}
	}
	if len(extraCmdArgs) > 0 {
		return fmt.Errorf("sail: %v needs a compiled project (%s); run `reproflow compile` first", extraCmdArgs, spec.FileName)
	}
	imageName, err := nix.RunCapture(nix.Mode(opts.Mode), "eval", flakeRef+"#container.passthru.imageName", "--raw")
	if err != nil {
		return fmt.Errorf("failed to eval imageName: %w", err)
	}
	imageTag, err := nix.RunCapture(nix.Mode(opts.Mode), "eval", flakeRef+"#container.passthru.imageTag", "--raw")
	if err != nil {
		return fmt.Errorf("failed to eval imageTag: %w", err)
	}
	full := imageName + ":" + imageTag
	args := append([]string{"run", "--rm", full}, extraRunArgs...)
	return nix.RunExternal("docker", args...)
}

func cmdHash(opts GlobalOptions, flakeRef string) error {
	h, err := hashNode(opts, flakeRef)
	if err != nil {
		return err
	}
	fmt.Println(h)
	return nil
}

func hashNode(opts GlobalOptions, flakeRef string) (string, error) {
	target := flakeRef + "#node"
	out, err := nix.RunCapture(nix.Mode(opts.Mode), "build", target, "--no-link", "--rebuild", "--print-out-paths")
	if err != nil {
		return "", fmt.Errorf("nix build for hash failed: %w", err)
	}
	out = strings.TrimSpace(out)
	if out == "" {
		return "", fmt.Errorf("empty outpath from nix build")
	}
	h, err := nix.RunCapture(nix.Mode(opts.Mode), "hash", "path", out)
	if err != nil {
		return "", fmt.Errorf("nix hash path failed: %w", err)
	}
	return strings.TrimSpace(h), nil
}

func cmdCheck(opts GlobalOptions, flakeRef string) error {
	h1, err := hashNode(opts, flakeRef)
	if err != nil {
		return err
	}
	h2, err := hashNode(opts, flakeRef)
	if err != nil {
		return err
	}
	fmt.Printf("First build:  %s\n", h1)
	fmt.Printf("Second build: %s\n", h2)
	if h1 == h2 {
		fmt.Println("Build is reproducible")
	} else {
		fmt.Println("Build is not reproducible")
	}
	return nil
}
