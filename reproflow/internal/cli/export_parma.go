package cli

// `reproflow export parma`: translate compiled nodes into parma-light node
// declarations. An optional add-on: it only reads reproflow.spec.json and the
// loaded image, and changes nothing but an additional docker tag.
//
// parma-light starts a node as `docker run --rm -v HOST:PATH -e VAR=VALUE IMAGE`:
// no arguments, no entrypoint, files only as mounts at fixed container paths.
// Only nodes that already work that way can be exported; everything else is
// reported, never adapted.

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path"
	"regexp"
	"sort"
	"strconv"
	"strings"

	"reproflow/internal/spec"
)

var parmaName = regexp.MustCompile(`^[a-zA-Z][a-zA-Z0-9_]*$`)

// parmaIdent turns a name into one parma accepts (letters, digits, underscores).
func parmaIdent(s string) string {
	s = regexp.MustCompile(`[^a-zA-Z0-9_]+`).ReplaceAllString(s, "_")
	if s == "" || !regexp.MustCompile(`^[a-zA-Z]`).MatchString(s) {
		s = "n_" + s
	}
	return s
}

type parmaChannel struct {
	Type   string `json:"type"`
	Format string `json:"format"`
	Path   string `json:"path_in_container,omitempty"`
	EnvVar string `json:"environment_var_in_container,omitempty"`
	// PARMA-light 2.1 passes values (not files) as command-line parameters: "--flag value".
	Param string `json:"command_line_parameter,omitempty"`
}

// parmaValueType maps an interface parameter type to PARMA-light's value types.
func parmaValueType(t string) (typ, format string) {
	switch t {
	case "int", "float", "bool":
		return t, "any"
	default:
		return "str", "str"
	}
}

type parmaImage struct {
	Name    string `json:"name"`
	Version string `json:"version"`
}

type parmaNode struct {
	Name   string                  `json:"name"`
	Image  parmaImage              `json:"image"`
	Entry  string                  `json:"entrypoint,omitempty"` // proposed; current parma-light rejects it
	Input  map[string]parmaChannel `json:"input"`
	Output map[string]parmaChannel `json:"output"`
}

// parmaNodeFor translates one node, or explains why parma can't run it as it is.
func parmaNodeFor(s *spec.Spec, name string, image parmaImage, withEntrypoint bool) (*parmaNode, []string, []string) {
	node := s.Nodes[name]
	var problems, notes []string
	// A project with one node is that node: its name alone (classification_metrics, not
	// classification_metrics_run); with several, project_node keeps them apart.
	nodeName := s.Project.Name + "_" + name
	if len(s.Nodes) == 1 {
		nodeName = s.Project.Name
	}
	n := &parmaNode{Name: parmaIdent(nodeName), Image: image,
		Input: map[string]parmaChannel{}, Output: map[string]parmaChannel{}}
	if name != s.DefaultNode {
		if withEntrypoint {
			n.Entry = s.Container.Entrypoints[name]
			notes = append(notes, fmt.Sprintf("%s: \"entrypoint\" is a proposed field; parma-light rejects it until it supports entrypoints", name))
		} else {
			problems = append(problems, fmt.Sprintf("%s is not the image's default node (%s): parma-light runs the default entrypoint only "+
				"(--with-entrypoint emits the proposed \"entrypoint\" field)", name, s.DefaultNode))
		}
	}
	addInput := func(channel string, c parmaChannel) {
		if _, taken := n.Input[channel]; taken {
			problems = append(problems, fmt.Sprintf("%s: two inputs map to the channel name %q", name, channel))
		}
		n.Input[channel] = c
	}
	if iface := node.Interface; iface != nil {
		// Value channels: the environment variables the node takes, except those that only
		// locate files (their defaults are paths in the container; parma-light mounts there).
		for _, p := range iface.Env {
			if len(p.Reads)+len(p.Writes)+len(p.Updates) > 0 {
				continue
			}
			channel := parmaIdent(strings.ToLower(p.Name))
			if p.Role == "seed" {
				channel = "seed"
			}
			if p.Role == "secret" {
				notes = append(notes, fmt.Sprintf("%s: %s is a secret; parma-light passes it as a plain environment variable", name, p.Name))
			}
			addInput(channel, parmaChannel{Type: "environment_var", Format: "str", EnvVar: p.Name})
		}
		// Flags that carry values become input channels passed as command-line parameters
		// (PARMA-light 2.1); flags that carry files are handled with their artifacts below.
		for _, p := range iface.Args {
			if len(p.Reads)+len(p.Writes)+len(p.Updates) > 0 {
				continue
			}
			channel := parmaIdent(p.Name)
			if p.Role == "seed" {
				channel = "seed"
			}
			typ, format := parmaValueType(p.Type)
			if p.Type == "bool" {
				// a switch takes no value; PARMA-light always passes "--flag value"
				notes = append(notes, fmt.Sprintf("%s: %s is a switch (no value), which PARMA-light can't pass; the node runs without it", name, p.Flag))
				continue
			}
			addInput(channel, parmaChannel{Type: typ, Format: format, Param: p.Flag})
		}
		if node.Seed != nil && node.Seed.Env != "" {
			if _, ok := n.Input["seed"]; !ok { // a spec whose interface predates the profile's seed variable
				addInput("seed", parmaChannel{Type: "environment_var", Format: "str", EnvVar: node.Seed.Env})
			}
		}
		for stream, raw := range iface.Streams {
			var v string
			if json.Unmarshal(raw, &v) != nil { // an object: the stream carries an artifact
				problems = append(problems, fmt.Sprintf("%s: %s carries an artifact; parma-light connects files only (proposal P5: streams)", name, stream))
			}
		}
	} else {
		if node.Seed != nil {
			if node.Seed.Arg != "" {
				problems = append(problems, fmt.Sprintf("%s: the seed is a CLI argument (%s); parma-light passes no arguments, bind it to an env var", name, node.Seed.Arg))
			} else {
				addInput("seed", parmaChannel{Type: "environment_var", Format: "str", EnvVar: node.Seed.Env})
			}
		}
		if node.Options != nil {
			for _, v := range node.Options.Env {
				addInput(parmaIdent(strings.ToLower(v)), parmaChannel{Type: "environment_var", Format: "str", EnvVar: v})
			}
		}
	}
	workdir := s.Container.Workdir
	if workdir == "" {
		workdir = "/work"
	}
	for _, io := range []struct {
		role  string
		names []string
		into  map[string]parmaChannel
	}{{"input", node.Inputs, n.Input}, {"output", node.Outputs, n.Output}} {
		for _, art := range io.names {
			if a := s.Artifacts[art]; a.Source != nil {
				// pinned (Hugging Face, URL): part of the image, not a channel
				notes = append(notes, fmt.Sprintf("%s: %s %s is pinned (%s) and built into the image; no channel", name, io.role, art, a.Source.Ref))
				continue
			}
			b, bound := node.Bindings[art]
			switch {
			case !bound:
				problems = append(problems, fmt.Sprintf("%s: %s %s has no binding; parma-light mounts files at fixed paths, bind it with { path = \"/data/...\" }", name, io.role, art))
				continue
			case b.Arg != "" && b.Default == "":
				problems = append(problems, fmt.Sprintf("%s: %s %s is named by the argument %s, which has no default; PARMA-light passes "+
					"files only by path (a mount or an environment variable), not as arguments: give %s a default path, or "+
					"bind the artifact to an environment variable or a fixed path", name, io.role, art, b.Arg, b.Arg))
				continue
			case b.Env != "" && b.Default == "":
				problems = append(problems, fmt.Sprintf("%s: %s %s is read from env %s; parma-light puts host paths into env vars for images, "+
					"bind it to a fixed path or give the variable a default (the path inside the container)", name, io.role, art, b.Env))
				continue
			}
			p := b.Path
			if b.Env != "" || b.Arg != "" { // parma never sets it: the node uses the default inside the container
				p = path.Join(b.Default, b.File)
				if b.Arg != "" {
					notes = append(notes, fmt.Sprintf("%s: %s %s is mounted at %s, the default of %s (PARMA-light doesn't pass file arguments)", name, io.role, art, p, b.Arg))
				}
			}
			if !path.IsAbs(p) {
				p = path.Join(workdir, p)
			}
			a := s.Artifacts[art]
			c := parmaChannel{Type: "file", Format: "any", Path: p}
			if a.Kind == "dir" {
				c.Type = "directory"
			}
			if a.Format == "json" {
				c.Format = "json"
			}
			if !parmaName.MatchString(art) {
				problems = append(problems, fmt.Sprintf("%s: artifact name %q is not a valid parma channel name", name, art))
			}
			io.into[art] = c
		}
	}
	for _, req := range node.HostRequirements {
		if req.Device == spec.DeviceGPU {
			notes = append(notes, fmt.Sprintf("%s needs a GPU (%s): parma-light starts containers without --gpus; it only gets one where Docker's default runtime provides GPUs", name, req.Name))
		}
	}
	return n, problems, notes
}

// parmaImageTag finds the numeric tag of the parma image name that already
// points to imageID, or the next free one.
func parmaImageTag(name, imageID string) (version string, existing bool, err error) {
	out, err := exec.Command("docker", "images", "--no-trunc", "--format", "{{.Tag}} {{.ID}}", name).Output()
	if err != nil {
		return "", false, fmt.Errorf("docker images %s: %w", name, err)
	}
	highest := 0
	for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		tag, id, _ := strings.Cut(line, " ")
		n, err := strconv.Atoi(tag)
		if err != nil {
			continue
		}
		if id == imageID {
			return tag, true, nil
		}
		highest = max(highest, n)
	}
	return strconv.Itoa(highest + 1), false, nil
}

func cmdExport(flakeRef string, args []string) error {
	if len(args) == 0 || args[0] != "parma" {
		return fmt.Errorf("usage: reproflow export parma [--node NAME]... [--out FILE] [--image-name NAME] [--image-version N] [--no-retag] [--with-entrypoint] [--spec-only]")
	}
	args = args[1:]
	var nodes []string
	out, imageName, imageVersion := "", "", ""
	retag, withEntrypoint, specOnly := true, false, false
	for i := 0; i < len(args); i++ {
		a := args[i]
		key, value, hasValue := strings.Cut(a, "=")
		needsValue := map[string]bool{"--node": true, "--out": true, "--image-name": true, "--image-version": true}
		if needsValue[key] && !hasValue {
			if i+1 >= len(args) {
				return fmt.Errorf("export parma: %s requires a value", key)
			}
			i++
			value = args[i]
		}
		switch key {
		case "--node":
			nodes = append(nodes, value)
		case "--out":
			out = value
		case "--image-name":
			imageName = value
		case "--image-version":
			imageVersion = value
		case "--no-retag":
			retag = false
		case "--with-entrypoint":
			withEntrypoint = true
		case "--spec-only": // the declarations from the spec alone: no image needed, nothing tagged
			specOnly = true
		default:
			return fmt.Errorf("export parma: unknown argument %q", a)
		}
	}
	dir, err := projectDir(flakeRef)
	if err != nil {
		return err
	}
	s, err := spec.Load(dir)
	if err != nil {
		return fmt.Errorf("%s not found (%v) - run `reproflow compile` and `reproflow ship` first", spec.FileName, err)
	}
	if len(nodes) == 0 {
		nodes = []string{s.DefaultNode}
	}
	for _, n := range nodes {
		if _, ok := s.Nodes[n]; !ok {
			return fmt.Errorf("unknown node %q; nodes: %v", n, s.NodeOrder)
		}
	}

	if imageName == "" {
		imageName = strings.ToLower(parmaIdent(s.Project.Name))
	}
	if !parmaName.MatchString(imageName) {
		return fmt.Errorf("--image-name %q: parma-light needs letters, digits and underscores", imageName)
	}
	existing := false
	var imageID string
	if specOnly {
		if imageVersion == "" {
			imageVersion = "latest"
		}
		retag = false
	} else {
		// The image must be the one built from this spec.
		info, err := reportImageProvenanceTo(os.Stderr, s) // stdout carries the declarations
		if err != nil {
			return fmt.Errorf("%w (run `reproflow ship` first, or --spec-only)", err)
		}
		if label := info.Config.Labels["dev.reproflow.spec-digest"]; label != s.SpecDigest {
			return fmt.Errorf("the loaded image %s was built from another spec; run `reproflow ship` (after `reproflow compile`)", s.Container.Image)
		}
		imageID = info.ID
		if imageVersion == "" {
			if imageVersion, existing, err = parmaImageTag(imageName, imageID); err != nil {
				return err
			}
		}
	}
	if imageVersion != "latest" {
		if _, err := strconv.Atoi(imageVersion); err != nil {
			return fmt.Errorf("--image-version %q: parma-light versions are integers (or latest)", imageVersion)
		}
	}
	image := parmaImage{Name: imageName, Version: imageVersion}

	var problems, notes []string
	var decls []*parmaNode
	for _, n := range nodes {
		d, p, no := parmaNodeFor(s, n, image, withEntrypoint)
		problems, notes = append(problems, p...), append(notes, no...)
		decls = append(decls, d)
	}
	for _, n := range notes {
		logf("note: %s", n)
	}
	if len(problems) > 0 {
		sort.Strings(problems)
		return fmt.Errorf("parma-light can't run these nodes as they are (nothing exported):\n  - %s", strings.Join(problems, "\n  - "))
	}

	ref := imageName + ":" + imageVersion
	switch {
	case specOnly:
		logf("from the spec only: no image checked or tagged; parma-light needs %s to be %s (`reproflow ship`, then export without --spec-only)", ref, s.Container.Image)
	case existing:
		logf("image %s already is %s (%s)", ref, s.Container.Image, imageID)
	case retag:
		if err := exec.Command("docker", "tag", s.Container.Image, ref).Run(); err != nil {
			return fmt.Errorf("docker tag %s %s: %w", s.Container.Image, ref, err)
		}
		logf("tagged %s -> %s (%s)", s.Container.Image, ref, imageID)
	default:
		logf("not retagged; parma-light needs: docker tag %s %s", s.Container.Image, ref)
	}

	var buf bytes.Buffer
	for _, d := range decls {
		data, _ := json.MarshalIndent(d, "", "    ")
		fmt.Fprintf(&buf, "node %s;\n\n", data)
	}
	if out == "" {
		_, err = os.Stdout.Write(buf.Bytes())
		return err
	}
	if err := os.WriteFile(out, buf.Bytes(), 0o644); err != nil {
		return err
	}
	logf("wrote %d node declaration(s) to %s (image %s = spec %s)", len(decls), out, ref, s.SpecDigest[:12])
	return nil
}
