package cli

// Replaying a container run (`reproflow sail`): the same image, node, seed,
// arguments, output mount and GPUs, compared with the recorded run.

import (
	"fmt"
	"strings"

	"reproflow/internal/runlog"
	"reproflow/internal/spec"
)

func resail(log *runlog.RunLog, runlogOut string, allowChanged, restoreState bool, outputsTo string, extraArgs []string) error {
	img := log.Target.Image
	s, err := spec.Load(img.ProjectDir)
	if err != nil {
		return fmt.Errorf("replaying a container run of %s: %w", img.ProjectDir, err)
	}
	if s.SpecDigest != img.SpecDigest && !allowChanged {
		return fmt.Errorf("the project changed since the run (spec %s, now %s); --allow-changed-target replays with the current one",
			short(img.SpecDigest), short(s.SpecDigest))
	}
	if now := imageID(s.Container.Image); now == "" {
		return fmt.Errorf("image %s is not loaded: `reproflow ship` builds it", s.Container.Image)
	} else if now != img.Digest && !allowChanged {
		return fmt.Errorf("image %s was rebuilt since the run (%s, now %s); --allow-changed-target replays with the current one",
			s.Container.Image, short(img.Digest), short(now))
	}
	flags := projectFlags{node: img.Node, out: "out", shmSize: "default", runlogOut: runlogOut, rerun: log, restoreState: restoreState}
	workdir := s.Container.Workdir
	if workdir == "" {
		workdir = "/work"
	}
	for _, m := range log.Invocation.ContainerMounts {
		if m.Role == "out" {
			flags.out = m.Host + ":" + m.Container
		}
	}
	flags.dockerArgs = log.Invocation.ContainerUserFlags
	// --outputs-to: the output directory's mount gets a new host side, so the
	// replay writes next to the original run instead of over it (outputs mounted
	// on their own, outside that directory, are not moved).
	if outputsTo != "" {
		ctr := workdir + "/out"
		if _, c, ok := strings.Cut(flags.out, ":"); ok {
			ctr = c
		}
		flags.out = outputsTo + ":" + ctr
	}
	ca := log.Invocation.ContainerArgs
	for i := 0; i+1 < len(ca); i++ {
		switch ca[i] {
		case "-v": // runlogs before container_mounts
			if host, ok := strings.CutSuffix(ca[i+1], ":"+workdir+"/out"); ok && len(log.Invocation.ContainerMounts) == 0 {
				flags.out = host
			}
		case "--gpus":
			flags.gpus = ca[i+1]
		case "--shm-size":
			flags.shmSize = ca[i+1]
		}
	}
	// An env-bound seed travels as an option; an arg-bound one is in the arguments.
	if seed := log.Invocation.Seed; seed != nil && seed.Value != nil && strings.HasPrefix(seed.Binding, "env:") {
		flags.seed = seed.Value
	}
	logf("Replaying container run %s (node %s, image %s)", log.RunID, img.Node, s.Container.Image)
	return sailFromSpec(img.ProjectDir, s, flags, append(append([]string{}, log.Invocation.Args...), extraArgs...))
}

func short(digest string) string {
	if d, ok := strings.CutPrefix(digest, "sha256:"); ok && len(d) > 12 {
		return "sha256:" + d[:12]
	}
	return digest
}
